"""Write a project as dbt models. dbt then owns execution and the DAG."""

import json
import re
from pathlib import Path

from sqlglot import exp
from sqlglot.errors import ErrorLevel

from .api import SelectJoinError, reference_name

FOLDER = "selectjoin"
_MATERIALIZED = {"external": "ephemeral", "ephemeral": "ephemeral", "view": "view"}
_MATERIALIZED |= {"table": "table", "incremental": "incremental"}


def dbt_name(name: str) -> str:
    """dbt model names cannot contain dots."""
    return name.replace(".", "__")


def _jinja(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


_TEMPLATE = re.compile(r"\{\{|\{%|\{#")


def _plain(text: str, name: str, what: str) -> str:
    """dbt renders model SQL and descriptions as Jinja, so template syntax must not pass."""
    found = _TEMPLATE.search(text)
    if found:
        raise SelectJoinError(
            f"Cannot export '{name}' to dbt: its {what} contains '{found.group()}', "
            "which dbt would run as a template. Remove it from the model."
        )
    return text


def _model_sql(project, name, dialect):
    """One unit's own query, with upstream units and physical tables as dbt references."""
    from .function_registry import lower_functions
    from .rendering import cte_query, readable_references

    unit = project.units[name]
    query = lower_functions(unit.query.copy(), dialect)
    encoded = {reference_name(other): other for other in project.units}
    local = {cte.alias for cte in query.find_all(exp.CTE)}
    replacements, sources = {}, set()

    def placeholder(table, jinja, alias):
        token = f"__sj_dbt_{len(replacements)}__"
        replacements[token] = jinja
        if not table.alias:
            # Columns are qualified with the old table name; keep it as the alias.
            table.set("alias", exp.TableAlias(this=exp.to_identifier(alias, quoted=True)))
        table.set("this", exp.to_identifier(token, quoted=False))
        table.set("db", None)
        table.set("catalog", None)

    # Record what each table is before readable_references renames it.
    targets = []
    for table in query.find_all(exp.Table):
        if table.name in encoded and not table.db:
            targets.append((table, "ref", encoded[table.name]))
        elif table.db and table.name not in local:
            targets.append((table, "source", (table.catalog or None, table.db, table.name)))
    query = readable_references(query, project.units)
    for table, kind, target in targets:
        if kind == "ref":
            external = project.externals.get(target)
            jinja = (
                f"{{{{ ref({_jinja(external.project)}, {_jinja(external.name)}) }}}}"
                if external
                else f"{{{{ ref({_jinja(dbt_name(target))}) }}}}"
            )
            placeholder(table, jinja, table.name)
        else:
            sources.add(target)
            _, schema, relation = target
            placeholder(table, f"{{{{ source({_jinja(schema)}, {_jinja(relation)}) }}}}", relation)
    try:
        sql = cte_query(query).sql(dialect=dialect, pretty=True, unsupported_level=ErrorLevel.RAISE)
    except Exception as error:
        raise SelectJoinError(f"Cannot export '{name}': {error}") from error
    _plain(sql, name, "SQL")
    for token, jinja in replacements.items():
        sql = sql.replace(token, jinja)
    return sql, sources


def _config(unit, name):
    options = [f"materialized={_jinja(_MATERIALIZED[unit.materialization])}"]
    if unit.materialization == "incremental" and unit.unique_key:
        options.append(f"unique_key={json.dumps(list(unit.unique_key))}")
    relation = exp.to_table(unit.relation).name if unit.relation else None
    if relation and relation != dbt_name(name):
        options.append(f"alias={_jinja(relation)}")
    return "{{ config(" + ", ".join(options) + ") }}"


def _yaml(value) -> str:
    return json.dumps(value, ensure_ascii=False)  # a JSON string is a valid YAML scalar


def _models_yml(project, names):
    lines = ["version: 2", "", "models:"]
    for name in names:
        unit = project.units[name]
        lines.append(f"  - name: {dbt_name(name)}")
        if unit.description:
            lines.append(
                f"    description: {_yaml(_plain(unit.description, name, 'description'))}"
            )
        if unit.columns:
            lines.append("    columns:")
        for column, data_type in (unit.columns or {}).items():
            lines.append(f"      - name: {_yaml(column)}")
            lines.append(f"        data_type: {_yaml(data_type)}")
            if column in (unit.column_descriptions or {}):
                text = _plain(unit.column_descriptions[column], name, "column description")
                lines.append(f"        description: {_yaml(text)}")
            if column in unit.grain:
                # A composite grain is unique only as a combination, which needs a dbt package.
                tests = ["unique", "not_null"] if len(unit.grain) == 1 else ["not_null"]
                lines.append(f"        data_tests: [{', '.join(tests)}]")
    return "\n".join(lines) + "\n"


def _sources_yml(sources):
    lines = ["version: 2", "", "sources:"]
    by_schema = {}
    for catalog, schema, relation in sorted(sources, key=lambda item: (item[1], item[2])):
        by_schema.setdefault(schema, (catalog, []))[1].append(relation)
    for schema, (catalog, relations) in by_schema.items():
        lines.append(f"  - name: {_yaml(schema)}")
        if catalog:
            lines.append(f"    database: {_yaml(catalog)}")
        lines.append("    tables:")
        lines.extend(f"      - name: {_yaml(relation)}" for relation in relations)
    return "\n".join(lines) + "\n"


def export_dbt(project, *, dialect=None) -> dict[Path, str]:
    """Return {path relative to a dbt project: file content} for every owned unit."""
    project._ensure_validated()
    dialect = dialect or project.dialect
    names = [name for name in project.order() if name not in project.externals]
    if not names:
        raise SelectJoinError("Nothing to export: the project has no sources or models.")
    base = Path("models") / FOLDER
    files, sources, taken = {}, set(), {}
    for name in names:
        unit = project.units[name]
        if dbt_name(name) in taken:
            raise SelectJoinError(
                f"'{name}' and '{taken[dbt_name(name)]}' both export as dbt model "
                f"'{dbt_name(name)}'."
            )
        taken[dbt_name(name)] = name
        sql, used = _model_sql(project, name, dialect)
        sources |= used
        header = [_config(unit, name)]
        if unit.materialization == "incremental":
            header.append(
                "-- SelectJoin date windows are not exported: this model reprocesses its whole\n"
                "-- input on every run. Add an is_incremental() filter to limit it."
            )
        folder = "sources" if unit.kind == "source" else (unit.layer or "models")
        files[base / folder / f"{dbt_name(name)}.sql"] = "\n".join(header) + "\n\n" + sql + "\n"
    files[base / "_selectjoin__models.yml"] = _models_yml(project, names)
    if sources:
        files[base / "_selectjoin__sources.yml"] = _sources_yml(sources)
    return files


def write_dbt(project, output: Path, *, dialect=None, force=False) -> list[Path]:
    """Write the export into a dbt project directory, refusing to replace files by default."""
    output = Path(output)
    files = {
        output / path: content for path, content in export_dbt(project, dialect=dialect).items()
    }
    existing = [path for path in files if path.exists()]
    if existing and not force:
        raise SelectJoinError(
            f"{len(existing)} exported files already exist, for example {existing[0]}. "
            "Use --force to regenerate them."
        )
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return sorted(files)
