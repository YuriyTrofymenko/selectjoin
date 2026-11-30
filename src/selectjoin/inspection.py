"""Offline contracts and column lineage over SQLGlot expression trees."""

import re
from pathlib import Path

from sqlglot import exp
from sqlglot.lineage import lineage
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from .api import SelectJoinError, closest, reference_name
from .contracts import declared_schema


def _tables(query):
    return {
        id(table): table
        for scope in traverse_scope(query)
        for table in scope.sources.values()
        if isinstance(table, exp.Table) and isinstance(table.this, exp.Identifier)
    }.values()


def _table_key(table, dialect):
    table = table.copy()
    table.set("alias", None)
    return table.sql(dialect=dialect)


def analyze(project, *, names=None, previous=None):
    results = dict(previous or {})
    raw_schemas = {}
    for unit in project.units.values():
        for table in _tables(unit.query):
            schema = table.meta.get("selectjoin_schema")
            if schema:
                key = _table_key(table, project.dialect)
                if key in raw_schemas and raw_schemas[key] != schema:
                    raise SelectJoinError(f"Conflicting schema declarations for {key}.")
                raw_schemas[key] = schema
    for name in project.order() if names is None else names:
        unit = project.unit(name)
        query = unit.query.copy()
        for node in query.walk():
            alias = node.args.get("alias")
            if isinstance(node, (exp.Table, exp.Subquery, exp.CTE)) and isinstance(
                alias, exp.Identifier
            ):
                node.set("alias", exp.TableAlias(this=alias.copy()))
        for alias in query.find_all(exp.TableAlias):
            if isinstance(alias.this, str):
                alias.set("this", exp.to_identifier(alias.this))
        schemas, labels = {}, {}
        complete = True
        for table in _tables(query):
            dependency = table.meta.get("selectjoin_ref")
            if dependency:
                schema = results[dependency]["columns"]
                key = reference_name(dependency)
                labels[key] = dependency
            else:
                raw = _table_key(table, project.dialect)
                schema = raw_schemas.get(raw)
                key = reference_name("raw." + raw)
                labels[key] = raw
                if not table.alias:
                    table.set("alias", exp.TableAlias(this=table.this.copy()))
                table.set("this", exp.to_identifier(key))
                table.set("db", None)
                table.set("catalog", None)
            if schema is None:
                complete = False
            else:
                schemas[key] = schema
        try:
            from .function_registry import lower_functions

            query = lower_functions(query, project.dialect)
            contracts = declared_schema(schemas.items(), project.dialect)
            qualified = qualify(
                query,
                dialect=project.dialect,
                schema=contracts,
                validate_qualify_columns=complete,
                identify=False,
            )
            typed = annotate_types(qualified, schema=contracts, dialect=project.dialect)
            for scope in traverse_scope(typed):
                _validate_sql_clauses(scope.expression)
                _validate_grouping(scope.expression)
            for aggregate in typed.find_all(exp.Sum, exp.Avg):
                if _family(aggregate.this.type) in {"text", "BOOLEAN"}:
                    raise SelectJoinError("SUM/AVG require numeric inputs; cast explicitly.")
            names = typed.named_selects
            known = bool(names) and "*" not in names and all(names)
            if known and len(set(names)) != len(names):
                raise SelectJoinError(
                    "Output columns must have unique names; select explicit aliases."
                )
            columns = (
                {
                    item.alias_or_name: (
                        item.type.sql(dialect=project.dialect) if item.type else "UNKNOWN"
                    )
                    for item in typed.selects
                }
                if known
                else None
            )
            if columns is not None and any(key not in columns for key in unit.grain):
                raise SelectJoinError(f"Grain columns are missing from the output: {unit.grain}.")
            for union in typed.find_all(exp.SetOperation):
                left, right = union.this.selects, union.expression.selects
                if not any(item.is_star for item in (*left, *right)) and len(left) != len(right):
                    raise SelectJoinError("Set operations require matching output column counts.")
                for first, second in zip(left, right):
                    families = {_family(first.type), _family(second.type)}
                    if "unknown" not in families and len(families) > 1:
                        raise SelectJoinError(
                            "Set operation column types are incompatible; cast explicitly."
                        )
            roots = (
                lineage(
                    None,
                    typed,
                    schema=contracts,
                    dialect=project.dialect,
                    validate_qualify_columns=False,
                )
                if known
                else {}
            )
            edges = []
            for output, root in roots.items():
                for node in root.walk():
                    if isinstance(node.expression, exp.Table):
                        table = node.expression
                        upstream = labels.get(table.name, table.name)
                        edges.append(
                            {
                                "from_model": upstream,
                                "from_column": exp.to_column(
                                    node.name, dialect=project.dialect
                                ).name,
                                "to_model": name,
                                "to_column": output,
                            }
                        )
            results[name] = {
                "columns": columns,
                "validated_inputs": complete,
                "edges": edges,
                "query": typed,
            }
        except Exception as error:
            if isinstance(error, SelectJoinError) and error.located:
                raise  # already says where; do not wrap it again
            # SQLGlot reports positions in generated SQL, which mean nothing to the author.
            message = re.sub(r"\s*Line: \d+, Col: \d+", "", str(error)).strip()
            file, line, suggestion = unit.path.relative_to(project.root), None, None
            available = {key for schema in schemas.values() for key in schema}
            columns = list(unit.query.find_all(exp.Column))
            for col in columns:
                if col.name not in available and col.name in message:
                    source = col.meta.get("selectjoin_location")
                    if source:
                        path, line = source
                        path = Path(path)
                        file = (
                            path.relative_to(project.root)
                            if path.is_relative_to(project.root)
                            else path
                        )
                    # Names the model defines itself (aliases, other columns) are as
                    # likely to be what was meant as the upstream columns.
                    defined = {alias.alias for alias in unit.query.find_all(exp.Alias)}
                    defined |= {other.name for other in columns if other.name != col.name}
                    suggestion = closest(col.name, (available | defined) - {col.name, ""})
                    break
            raise SelectJoinError.at(
                message, file=file, line=line, unit=name, suggestion=suggestion
            ) from error
    return results


def _validate_sql_clauses(query):
    if not isinstance(query, exp.Select):
        return
    clauses = [("where", query.args.get("where")), ("group_by", query.args.get("group"))]
    clauses.extend(("join on", join.args.get("on")) for join in query.args.get("joins", []))
    for label, clause in clauses:
        if clause is not None and any(
            isinstance(node, (exp.AggFunc, exp.Window))
            for node in clause.walk(prune=lambda n: isinstance(n, exp.Query))
        ):
            raise SelectJoinError(
                f"{label} cannot contain aggregate/window functions. "
                "Use having(), qualify(), or a named CTE step."
            )
    having = query.args.get("having")
    if having is not None and any(
        isinstance(node, exp.Window)
        for node in having.walk(prune=lambda n: isinstance(n, exp.Query))
    ):
        raise SelectJoinError("having() cannot contain window functions; use qualify().")


def _validate_grouping(query):
    """Reject ungrouped outputs; do not infer functional dependencies from data."""
    if not isinstance(query, exp.Select):
        return
    group = query.args.get("group")

    def is_aggregate(node):
        parent = node.parent
        while parent is not None and not isinstance(parent, exp.Query):
            if isinstance(parent, exp.AggFunc):
                break
            if isinstance(parent, exp.Window):
                return False
            parent = parent.parent
        if isinstance(node, (exp.Filter, exp.WithinGroup)) and node.this.find(exp.AggFunc):
            return not isinstance(node.parent, exp.Window)
        return isinstance(node, exp.AggFunc) and not (
            isinstance(node.parent, exp.Window) and node.parent.this is node
        )

    clauses = [*query.expressions]
    for key in ("having", "order", "qualify"):
        if query.args.get(key):
            clauses.append(query.args[key])
    has_aggregate = any(
        is_aggregate(node)
        for clause in clauses
        for node in clause.walk(prune=lambda n: isinstance(n, exp.Query))
    )
    if group is None and not has_aggregate:
        return
    # Complex grouping constructs keep their dialect semantics in the advanced API.
    if group is not None and any(
        group.args.get(key) for key in ("rollup", "cube", "grouping_sets")
    ):
        return
    grouped = {item.sql() for item in group.expressions} if group is not None else set()

    def validate(node):
        if node.sql() in grouped or is_aggregate(node) or isinstance(node, exp.Query):
            return
        if isinstance(node, exp.Column):
            raise SelectJoinError(
                f"'{node.name}' is not grouped or aggregated. "
                "Add it to group_by(), aggregate it, or remove it from the output."
            )
        for child in node.iter_expressions():
            validate(child)

    for clause in clauses:
        validate(clause)


def _family(dtype):
    name = dtype.this.name if isinstance(dtype, exp.DataType) else "UNKNOWN"
    if name in {"UNKNOWN", "NULL", "USERDEFINED"}:
        return "unknown"
    if name in {"TEXT", "VARCHAR", "CHAR", "NVARCHAR", "NCHAR"}:
        return "text"
    if name in {"DATE", "TIMESTAMP", "TIMESTAMPTZ", "TIMESTAMPLTZ", "DATETIME"}:
        return "temporal"
    if name in {
        "INT",
        "BIGINT",
        "SMALLINT",
        "TINYINT",
        "FLOAT",
        "DOUBLE",
        "DECIMAL",
        "UBIGINT",
        "UINT",
        "USMALLINT",
        "UTINYINT",
    }:
        return "number"
    return name


def validate_check(project, query, dependencies):
    schemas = {reference_name(name): project._analysis[name]["columns"] for name in dependencies}
    if all(schema is not None for schema in schemas.values()):
        tree = query.copy()
        for node in tree.walk():
            alias = node.args.get("alias")
            if isinstance(node, (exp.Table, exp.Subquery, exp.CTE)) and isinstance(
                alias, exp.Identifier
            ):
                node.set("alias", exp.TableAlias(this=alias.copy()))
        try:
            qualify(
                tree,
                dialect=project.dialect,
                schema=declared_schema(schemas.items(), project.dialect),
                identify=False,
            )
        except Exception as error:
            raise SelectJoinError(f"Invalid check query: {error}") from error


def describe(project, name, *, include_expanded=True):
    unit = project.unit(name)
    analysis = project._analysis[name]
    local = unit.query.copy()
    from .rendering import cte_query, readable_references

    local = cte_query(readable_references(local, project.units))
    return {
        "name": name,
        "kind": unit.kind,
        "layer": unit.layer,
        "grain": list(unit.grain),
        "materialization": unit.materialization,
        "relation": unit.relation or name,
        "unique_key": list(unit.unique_key),
        "join_relationships": [
            {
                "relation": join.this.alias_or_name,
                "relationship": join.meta["selectjoin_relationship"],
                "verified": False,
            }
            for join in unit.query.find_all(exp.Join)
            if join.meta.get("selectjoin_relationship")
        ],
        "partition_by": unit.partition_by,
        "window": unit.window,
        "full_refresh": project.full_refresh,
        "windows": [project.windows[key].describe() for key in unit.windows],
        "path": str(unit.path.relative_to(project.root)),
        "description": unit.description,
        "columns": analysis["columns"],
        "column_descriptions": dict(unit.column_descriptions or {}),
        "validated_inputs": analysis["validated_inputs"],
        "upstream": sorted(unit.dependencies),
        "downstream": project.related(name, "downstream", direct=True),
        "local_sql": local.sql(dialect=project.dialect, pretty=True) + ";\n",
        "expanded_sql": project.compile(name, readable=True) if include_expanded else None,
    }


def _neighborhood(seed, edges, *, depth, direction, limit):
    from collections import defaultdict

    upstream, downstream = defaultdict(set), defaultdict(set)
    for left, right in edges:
        upstream[right].add(left)
        downstream[left].add(right)
    selected, limited = {seed}, False
    for adjacency in (
        [upstream, downstream]
        if direction == "both"
        else [upstream if direction == "upstream" else downstream]
    ):
        visited, frontier = {seed}, {seed}
        hops = 0
        while frontier and (depth is None or hops < depth):
            following = set()
            for item in sorted(frontier):
                for neighbor in sorted(adjacency[item] - visited):
                    if neighbor not in selected and len(selected) >= limit:
                        limited = True
                        continue
                    selected.add(neighbor)
                    visited.add(neighbor)
                    following.add(neighbor)
            frontier = following
            hops += 1
    boundary = sum((left in selected) != (right in selected) for left, right in edges)
    return selected, limited, boundary


def graph(
    project,
    name=None,
    column=None,
    *,
    depth=None,
    direction="both",
    limit=100,
    include_columns=True,
):
    if column and not name:
        raise SelectJoinError("Column lineage requires a model name.")
    if depth is not None and (type(depth) is not int or not 1 <= depth <= 10):
        raise SelectJoinError("Lineage depth must be between 1 and 10.")
    if type(limit) is not int or not 1 <= limit <= 500:
        raise SelectJoinError("Lineage limit must be between 1 and 500.")
    if direction not in ("both", "upstream", "downstream"):
        raise SelectJoinError("Lineage direction must be both, upstream, or downstream.")
    if name:
        project.unit(name)
    refs = [
        (dependency, unit.name)
        for unit in project.units.values()
        for dependency in sorted(unit.dependencies)
    ]
    edges = (
        [edge for result in project._analysis.values() for edge in result["edges"]]
        if include_columns
        else []
    )
    selected, limited, boundary = set(project.units), False, 0
    if column:
        columns = project._analysis[name]["columns"]
        if columns is None or column not in columns:
            raise SelectJoinError(
                f"Unknown output column '{name}.{column}'. Declare schemas for SELECT *."
            )
        pairs = [
            ((edge["from_model"], edge["from_column"]), (edge["to_model"], edge["to_column"]))
            for edge in edges
        ]
        chosen, limited, boundary = _neighborhood(
            (name, column), pairs, depth=depth, direction=direction, limit=limit
        )
        edges = [
            edge for edge, (left, right) in zip(edges, pairs) if left in chosen and right in chosen
        ]
        selected = {item[0] for item in chosen}
        visible_count = len(chosen)
    elif name:
        selected, limited, boundary = _neighborhood(
            name, refs, depth=depth, direction=direction, limit=limit
        )
        edges = [
            edge
            for edge in edges
            if edge["from_model"] in selected and edge["to_model"] in selected
        ]
        visible_count = len(selected)
    else:
        visible_count = len(selected)
    downstream = {item: [] for item in project.units}
    for left, right in refs:
        downstream[left].append(right)
    # Inventory must not compile every ancestor query just to list graph nodes.
    nodes = [
        {
            "name": unit.name,
            "kind": unit.kind,
            "layer": unit.layer,
            "grain": list(unit.grain),
            "materialization": unit.materialization,
            "relation": unit.relation or unit.name,
            "path": str(unit.path.relative_to(project.root)),
            "columns": project._analysis[unit.name]["columns"],
            "upstream": sorted(unit.dependencies),
            "downstream": sorted(downstream[unit.name]),
        }
        for unit in project.units.values()
        if unit.name in selected
    ]
    return {
        "nodes": nodes,
        "ref_edges": [
            {"from": left, "to": right}
            for left, right in refs
            if left in selected and right in selected
        ],
        "column_edges": edges,
        "focus": name,
        "depth": depth,
        "direction": direction,
        "visible_count": visible_count,
        "total_models": len(project.units),
        "limited": limited,
        "boundary_edges": boundary,
        "note": "Column edges describe value expressions, including aggregate inputs. "
        "Filters, join conditions and row counts can also affect results.",
    }
