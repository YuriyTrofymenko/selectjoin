"""Named data operations. Every preset transforms the previous query's result."""

from collections.abc import Mapping

from sqlglot import exp

from .api import Context, SelectJoinError
from .query import Query
from .relation import Columns, Relation, expression

__all__ = [
    "cast_columns",
    "deduplicate",
    "drop_columns",
    "exclude_matching",
    "exclude_rows_matching",
    "fill_missing",
    "keep_first_row_per_key",
    "keep_matching",
    "keep_rows_matching",
    "lowercase_text",
    "normalize_text",
    "relation",
    "rename_columns",
    "replace_empty_strings_with_null",
    "replace_nulls",
    "trim_spaces",
    "uppercase_text",
]


def relation(name, *, schema=None, dialect="duckdb"):
    """Declare a standalone table for SQL generation; never read a database.

    Inside project models use source()/ref() and .pipeline() instead, so their
    dependencies remain visible to the project compiler.
    """
    table = Context("standalone", "source", dialect).table(name, schema=schema)
    query = Relation.from_(table, dialect=dialect)
    return query.select(*schema) if schema is not None else query


def _query(value):
    from .sql_api import Table

    if isinstance(value, Table):
        return Query.from_(value.to_expression(), dialect=value._dialect)
    if not isinstance(value, Query):
        raise SelectJoinError("Presets require a query or table; use relation() or .pipeline().")
    return value


def _columns(tree):
    """Resolve explicit outputs and simple stars without database discovery."""
    if isinstance(tree, exp.SetOperation):
        return _columns(tree.this)
    if isinstance(tree, exp.Subquery):
        return _columns(tree.this)
    if isinstance(tree, exp.Table):
        schema = tree.meta.get("selectjoin_schema")
        resolver = tree.meta.get("selectjoin_schema_resolver")
        if schema is None and resolver is not None:
            schema = resolver()
            if schema is not None:
                tree.meta["selectjoin_schema"] = schema
        return list(schema or {})
    if not isinstance(tree, exp.Select):
        return []
    outputs = []
    for item in tree.selects:
        if item.is_star:
            source = tree.args.get("from_")
            if source is None or tree.args.get("joins"):
                return []
            names = _columns(source.this)
            star = item.this if isinstance(item, exp.Column) else item
            if not names or any(star.args.values()):
                return []
            outputs.extend(names)
        elif item.alias_or_name:
            outputs.append(item.alias_or_name)
        else:
            return []
    return outputs


def _input(value, operation):
    query = _query(value)
    names = _columns(query.to_expression())
    if not names:
        from .contracts import output_schema

        names = list(output_schema(query.to_expression(), query.dialect) or {})
    if not names or len(names) != len(set(names)):
        raise SelectJoinError(
            f"{operation} needs known, unique output columns. "
            "Use .select(...) or .pipeline(...) with explicit columns, or declare a schema."
        )
    return query, names


def _names(values, operation):
    try:
        names = (values,) if isinstance(values, str) else tuple(values)
    except TypeError as error:
        raise SelectJoinError(f"{operation} requires non-empty column names.") from error
    if not names or any(not isinstance(name, str) or not name for name in names):
        raise SelectJoinError(f"{operation} requires non-empty column names.")
    if len(names) != len(set(names)):
        raise SelectJoinError(f"{operation} requires distinct column names.")
    return names


def _mapping(values, operation):
    if not isinstance(values, Mapping) or not values:
        raise SelectJoinError(f"{operation} requires a non-empty mapping of columns to values.")
    _names(values, operation)
    return values


def _require(names, requested, operation):
    missing = [name for name in requested if name not in names]
    if missing:
        raise SelectJoinError(f"{operation}: unknown output columns {missing}; available: {names}.")


def _project(query, names, replacements=None, renames=None):
    replacements, renames = replacements or {}, renames or {}
    outputs = []
    for name in names:
        value = replacements.get(name)
        value = value if value is not None else exp.column(name, quoted=True)
        outputs.append(value.as_(renames.get(name, name), quoted=True))
    result = Query.from_(query.as_("preset_input"), dialect=query.dialect).select(*outputs)
    return Relation.from_expression(result, dialect=query.dialect)


def rename_columns(query, names):
    """Rename columns atomically, keeping order and all other fields."""
    names = _mapping(names, "rename_columns")
    query, outputs = _input(query, "rename_columns")
    _require(outputs, names, "rename_columns")
    if any(not isinstance(name, str) or not name for name in names.values()):
        raise SelectJoinError("rename_columns requires non-empty destination column names.")
    renamed = [names.get(name, name) for name in outputs]
    if len(renamed) != len(set(renamed)):
        raise SelectJoinError("rename_columns would create duplicate output columns.")
    return _project(query, outputs, renames=names)


def drop_columns(query, *columns):
    """Remove named fields; misspellings and dropping every field are errors."""
    columns = _names(columns, "drop_columns")
    query, outputs = _input(query, "drop_columns")
    _require(outputs, columns, "drop_columns")
    kept = [name for name in outputs if name not in columns]
    if not kept:
        raise SelectJoinError("drop_columns must leave at least one output column.")
    return _project(query, kept)


def cast_columns(query, types):
    """Apply strict SQL casts, replacing fields in place. Invalid data may fail at runtime."""
    types = _mapping(types, "cast_columns")
    query, outputs = _input(query, "cast_columns")
    _require(outputs, types, "cast_columns")
    replacements = {}
    for name, dtype in types.items():
        if not isinstance(dtype, str) or not dtype.strip():
            raise SelectJoinError("cast_columns types must be non-empty SQL type names.")
        try:
            target = exp.DataType.build(dtype, dialect=query.dialect)
        except Exception as error:
            raise SelectJoinError(f"cast_columns: invalid type {dtype!r} for {name!r}.") from error
        replacements[name] = exp.Cast(this=exp.column(name, quoted=True), to=target)
    return _project(query, outputs, replacements)


def _replace_nulls(query, values, operation):
    values = _mapping(values, operation)
    query, outputs = _input(query, operation)
    _require(outputs, values, operation)
    replacements = {}
    for name, value in values.items():
        node = expression(value)
        if any(col.table for col in node.find_all(exp.Column)):
            raise SelectJoinError(f"{operation} expressions must use unqualified output columns.")
        _require(outputs, [col.name for col in node.find_all(exp.Column)], operation)
        replacements[name] = exp.Coalesce(this=exp.column(name, quoted=True), expressions=[node])
    return _project(query, outputs, replacements)


def replace_nulls(query, values):
    """Replace SQL NULLs in named columns; empty strings and other values are unchanged."""
    return _replace_nulls(query, values, "replace_nulls")


def fill_missing(query, values):
    """Compatibility name for replace_nulls(); replaces SQL NULLs only."""
    return _replace_nulls(query, values, "fill_missing")


def _text_columns(query, columns, operation, transform):
    columns = _names(columns, operation)
    query, outputs = _input(query, operation)
    _require(outputs, columns, operation)
    return _project(
        query,
        outputs,
        {name: expression(transform(Columns()[name])) for name in columns},
    )


def trim_spaces(query, *columns):
    """Remove leading/trailing ASCII spaces only; preserve tabs, newlines and inner spaces."""
    from .functions import trim_spaces as trim_value

    return _text_columns(query, columns, "trim_spaces", trim_value)


def lowercase_text(query, *columns):
    """Lowercase text using the engine's case rules; preserve spaces, empty strings and NULLs."""
    from .functions import lower

    return _text_columns(query, columns, "lowercase_text", lower)


def uppercase_text(query, *columns):
    """Uppercase text using the engine's case rules; preserve spaces, empty strings and NULLs."""
    from .functions import upper

    return _text_columns(query, columns, "uppercase_text", upper)


def replace_empty_strings_with_null(query, *columns):
    """Replace exactly '' with SQL NULL; do not trim or change case."""
    from .functions import replace_empty_strings_with_null as replace_value

    return _text_columns(query, columns, "replace_empty_strings_with_null", replace_value)


def _normalized(value, *, case="lower", blanks_as_null=True):
    if case not in ("lower", "upper", "preserve"):
        raise SelectJoinError("normalize_text case must be 'lower', 'upper', or 'preserve'.")
    if type(blanks_as_null) is not bool:
        raise SelectJoinError("normalize_text blanks_as_null must be a boolean.")
    node = exp.Trim(this=expression(value))
    if case != "preserve":
        node = (exp.Lower if case == "lower" else exp.Upper)(this=node)
    if blanks_as_null:
        node = exp.Nullif(this=node, expression=exp.convert(""))
    return node


def normalize_text(query, *columns, case="lower", blanks_as_null=True):
    """Compatibility bundle: SQL TRIM, case conversion and optional empty-string-to-NULL."""
    columns = _names(columns, "normalize_text")
    query, outputs = _input(query, "normalize_text")
    _require(outputs, columns, "normalize_text")
    return _project(
        query,
        outputs,
        {
            name: _normalized(
                exp.column(name, quoted=True), case=case, blanks_as_null=blanks_as_null
            )
            for name in columns
        },
    )


def _keep_first_row_per_key(query, by, order_by, operation):
    from .components import latest_per_key

    query, outputs = _input(query, operation)
    by = _names(by, operation)
    _require(outputs, by, operation)
    try:
        ordering = (
            (order_by,)
            if isinstance(order_by, (str, exp.Expression)) or hasattr(order_by, "to_expression")
            else tuple(order_by)
        )
    except TypeError as error:
        raise SelectJoinError(f"{operation} needs an explicit row ordering.") from error
    if not ordering:
        raise SelectJoinError(f"{operation} needs an explicit row ordering.")
    for item in ordering:
        if isinstance(item, str):
            nodes = (
                exp.select(exp.convert(1))
                .order_by(item, dialect=query.dialect)
                .args["order"]
                .expressions
            )
        else:
            nodes = [expression(item)]
        _require(
            outputs,
            [col.name for node in nodes for col in node.find_all(exp.Column)],
            operation,
        )
    projected = _project(query, outputs)
    result = latest_per_key(
        projected, by=[exp.column(name, quoted=True) for name in by], order_by=ordering
    )
    return Relation.from_expression(result, dialect=query.dialect)


def keep_first_row_per_key(query, *, by, order_by):
    """Keep the first explicitly ordered row per key; add tie breakers for determinism."""
    return _keep_first_row_per_key(query, by, order_by, "keep_first_row_per_key")


def deduplicate(query, *, by, order_by):
    """Compatibility name for keep_first_row_per_key(); not whole-row DISTINCT."""
    return _keep_first_row_per_key(query, by, order_by, "deduplicate")


def _matching(query, other, on, *, exclude, operation=None):
    operation = operation or ("exclude_matching" if exclude else "keep_matching")
    query, other = _query(query), _query(other)
    if query.dialect and other.dialect and query.dialect != other.dialect:
        raise SelectJoinError(f"{operation} requires inputs with the same dialect.")
    if isinstance(on, Mapping):
        keys = _mapping(on, operation)
        _names(keys.values(), operation)
    else:
        keys = {name: name for name in _names(on, operation)}
    for value, requested in ((query, keys), (other, keys.values())):
        known = _columns(value.to_expression())
        if not known:
            from .contracts import output_schema

            known = list(output_schema(value.to_expression(), value.dialect) or {})
        if known:
            _require(known, requested, operation)
    left, right = Columns("matching_left"), Columns("matching_right")
    predicate = exp.and_(
        *[(left[name] == right[target]).to_expression() for name, target in keys.items()]
    )
    matches = exp.select(exp.convert(1)).from_(other.as_("matching_right")).where(predicate)
    condition = exp.Exists(this=matches)
    if exclude:
        condition = exp.Not(this=condition)
    result = Query.from_(query.as_("matching_left"), dialect=query.dialect or other.dialect)
    return Relation.from_expression(result.where(condition), dialect=result.dialect)


def keep_matching(query, other, *, on):
    """Keep rows whose keys exist in other; duplicate matches never multiply rows.

    on='id', on=('id', 'date'), or on={'customer_id': 'id'}. NULL keys do not match.
    """
    return _matching(query, other, on, exclude=False)


def exclude_matching(query, other, *, on):
    """Keep rows whose keys do not exist in other. NULL keys are retained."""
    return _matching(query, other, on, exclude=True)


def keep_rows_matching(query, other, *, on):
    """Keep left rows with matching keys in other; never multiply rows. NULL keys do not match."""
    return _matching(query, other, on, exclude=False, operation="keep_rows_matching")


def exclude_rows_matching(query, other, *, on):
    """Exclude left rows with matching keys in other; retain NULL keys. Never add columns."""
    return _matching(query, other, on, exclude=True, operation="exclude_rows_matching")
