"""Prefer named CTEs to nested derived tables while preserving query semantics."""

from hashlib import sha256

from sqlglot import exp
from sqlglot.optimizer.eliminate_subqueries import eliminate_subqueries
from sqlglot.optimizer.scope import Scope, traverse_scope

from .api import SelectJoinError, readable_name, reference_name


def readable_references(query, unit_names):
    encoded = {reference_name(name): name for name in unit_names}
    reserved = {cte.alias for cte in query.find_all(exp.CTE) if cte.alias not in encoded}
    reserved.update(
        node.alias
        for node in query.find_all(exp.Subquery)
        if node.meta.get("selectjoin_named_stage")
    )
    reserved.update(
        table.name
        for table in query.find_all(exp.Table)
        if table.name not in encoded and not table.db and not table.catalog
    )
    names = {}
    for identifier, name in encoded.items():
        candidate, index = readable_name(name), 0
        while candidate in reserved:
            index += 1
            candidate = readable_name(name)[:50] + f"_model_{index}"
        reserved.add(candidate)
        names[identifier] = candidate
    for table in query.find_all(exp.Table):
        if table.name in names:
            table.set("this", exp.to_identifier(names[table.name], quoted=True))
    for cte in query.find_all(exp.CTE):
        if cte.alias in names:
            cte.set("alias", exp.TableAlias(this=exp.to_identifier(names[cte.alias], quoted=True)))
    for column in query.find_all(exp.Column):
        if column.table in names:
            column.set("table", exp.to_identifier(names[column.table], quoted=True))
    return query


def cte_query(query):
    query = query.copy()
    aliases = {
        "__sj_step": "input",
        "__sj_input": "input",
        "__sj_attributes": "attributes",
        "__sj_rows": "rows",
        "__sj_ranked": "ranked",
        "__sj_candidates": "candidates",
        "preset_input": "input",
    }
    anonymous_names = set()
    for node in query.walk():
        alias = node.args.get("alias")
        if isinstance(node, (exp.Table, exp.Subquery, exp.CTE)) and isinstance(
            alias, exp.Identifier
        ):
            node.set("alias", exp.TableAlias(this=alias.copy()))
    for alias in query.find_all(exp.TableAlias):
        if alias.name in aliases:
            name = _step_name(alias, aliases[alias.name])
            anonymous_names.add(name)
            alias.set("this", exp.to_identifier(name))
    for column in query.find_all(exp.Column):
        if column.table in aliases:
            column.set("table", exp.to_identifier(_step_name(column, aliases[column.table])))
    for subquery in reversed(list(query.find_all(exp.Subquery))):
        if subquery.meta.get("selectjoin_named_stage"):
            continue
        inner = subquery.this
        if not isinstance(inner, exp.Select) or len(inner.expressions) != 1:
            continue
        star = inner.expressions[0]
        if not isinstance(star, exp.Star) or any(star.args.values()):
            continue
        if any(value for key, value in inner.args.items() if key not in {"expressions", "from_"}):
            continue
        from_ = inner.args.get("from_")
        if not from_ or not isinstance(from_.this, exp.Table):
            continue
        if any(value for key, value in subquery.args.items() if key not in {"this", "alias"}):
            continue
        if isinstance(subquery.parent, exp.Lateral):
            continue
        table = from_.this.copy()
        if subquery.args.get("alias"):
            table.set("alias", subquery.args["alias"].copy())
        subquery.replace(table)

    # Lower before rendering so dialect fallbacks are lifted into CTEs too.
    query = query.transform(_lower_qualify, copy=False)
    # SQLGlot preserves lateral/pivot/scalar queries whose semantics require nesting.
    result = eliminate_subqueries(_lift_named_stages(query))
    qualifiers = {column.table for column in result.find_all(exp.Column)}
    for table in result.find_all(exp.Table):
        if (
            table.alias
            and (
                table.alias == table.name
                or (table.alias in anonymous_names and table.alias not in qualifiers)
            )
            and not table.args["alias"].args.get("columns")
        ):
            table.set("alias", None)
    return result


def _lift_named_stages(query):
    """Hoist explicit stages before optimization so deduplication keeps their names."""
    with_ = query.args.get("with_")
    existing = list(with_.expressions) if with_ else []
    owners = {id(cte): [] for cte in existing}
    remaining = []
    taken = {cte.alias for cte in existing}
    taken.update(
        table.name for table in query.find_all(exp.Table) if not table.db and not table.catalog
    )

    def uses_local_cte(scope):
        boundary = scope.expression.parent
        for source in scope.sources.values():
            if not isinstance(source, Scope):
                continue
            cte = source.expression.parent
            if not isinstance(cte, exp.CTE) or id(cte) in owners:
                continue
            parent = cte
            while parent is not None and parent is not boundary:
                parent = parent.parent
            if parent is None:
                return True
        return False

    scoped = {
        id(scope.expression.parent)
        for scope in traverse_scope(query)
        if scope.is_correlated_subquery or uses_local_cte(scope)
    }
    for node in reversed(list(query.find_all(exp.Subquery))):
        requested = node.meta.get("selectjoin_named_stage")
        if not requested or id(node) in scoped or isinstance(node.parent, exp.Lateral):
            continue
        owner = node.parent
        while owner is not None and id(owner) not in owners:
            owner = owner.parent
        name, index = requested, 1
        while name in taken:
            index += 1
            name = f"{requested}_{index}"
        taken.add(name)
        cte = exp.CTE(
            this=node.this.copy(),
            alias=exp.TableAlias(this=exp.to_identifier(name, quoted=True)),
        )
        table = exp.Table(this=exp.to_identifier(name, quoted=True))
        table.set("alias", node.args["alias"].copy())
        table.set("joins", node.args.get("joins"))
        node.replace(table)
        (owners[id(owner)] if owner is not None else remaining).append(cte)
    if remaining or any(owners.values()):
        ordered = [value for cte in existing for value in (*owners[id(cte)], cte)] + remaining
        with_ = with_.copy() if with_ else exp.With()
        with_.set("expressions", ordered)
        query.set("with_", with_)
    return query


def _lower_qualify(node):
    """Preserve QUALIFY -> DISTINCT -> ORDER/LIMIT and qualified input scope."""
    if not isinstance(node, exp.Select) or not node.args.get("qualify"):
        return node
    outputs = node.named_selects
    if not outputs or any(item.is_star or not item.alias_or_name for item in node.selects):
        raise SelectJoinError("qualify() needs explicit output columns and expression aliases.")
    predicate = node.args["qualify"].pop().this
    if predicate.find(exp.Query):
        raise SelectJoinError("Use a named CTE before qualify() containing a nested query.")
    tail = {
        key: node.args[key].pop()
        for key in ("distinct", "order", "limit", "offset")
        if node.args.get(key)
    }
    projected = {item.unalias().sql(): item.alias_or_name for item in node.selects}
    taken = set(outputs)

    def project(value):
        name = projected.get(value.sql())
        if (
            name is None
            and isinstance(value, exp.Column)
            and not value.table
            and value.name in taken
        ):
            name = value.name
        if name is None:
            index = len(taken)
            name = f"__sj_qualify_{index}"
            while name in taken:
                index += 1
                name = f"__sj_qualify_{index}"
            taken.add(name)
            projected[value.sql()] = name
            node.select(value.copy().as_(name, quoted=True), append=True, copy=False)
        return exp.column(name, quoted=True)

    def replace(value):
        if isinstance(value, (exp.Window, exp.AggFunc, exp.Column)):
            return project(value)
        return value

    predicate = predicate.transform(replace, copy=False)
    if "order" in tail:
        for ordered in tail["order"].expressions:
            value = ordered.this
            if isinstance(value, exp.Literal) and value.is_int:
                index = int(value.this) - 1
                if not 0 <= index < len(outputs):
                    raise SelectJoinError("ORDER BY position exceeds the number of output columns.")
                ordered.set("this", exp.column(outputs[index], quoted=True))
            else:
                ordered.set("this", project(value))
    alias = _step_name(node, "qualified_rows")
    result = (
        exp.select(*[exp.column(name, quoted=True) for name in outputs])
        .from_(node.subquery(alias), copy=False)
        .where(predicate, copy=False)
    )
    for key, value in tail.items():
        result.set(key, value)
    result.meta.update(node.meta)
    return result


def _step_name(node, step):
    while node is not None:
        owner = node.meta.get("selectjoin_model")
        if owner:
            prefix = owner.replace(".", "_")
            if len(prefix) > 40:
                prefix = prefix[:30] + "_" + sha256(owner.encode()).hexdigest()[:8]
            return prefix + "_" + step
        node = node.parent
    return step
