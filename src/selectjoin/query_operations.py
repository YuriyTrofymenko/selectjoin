"""Query composition, structured relations, and parameterized SQL artifacts."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlglot import Dialect, exp, parse_one

from .api import SelectJoinError
from .query import Query
from .relation import Relation, expression
from .sql_api import Table, validate_alias


@dataclass(frozen=True)
class CompiledSQL:
    sql: str
    parameters: Mapping = field(repr=False)
    dialect: str | None = None


def bind_parameters(sql, values, dialect):
    if not isinstance(values, Mapping):
        raise SelectJoinError("Parameters must be a name -> value mapping.")
    if any(not isinstance(name, str) for name in values):
        raise SelectJoinError("Parameter binding names must be strings.")
    tree = parse_one(sql, dialect=dialect)
    names = {node.name for node in tree.find_all(exp.Placeholder)}
    missing, extra = names - values.keys(), values.keys() - names
    if missing or extra:
        raise SelectJoinError(
            f"Parameter mismatch: missing={sorted(missing)}, unexpected={sorted(extra)}."
        )
    return CompiledSQL(sql, dict(values), dialect)


def recursive_cte(name, seed, step, *, distinct=False):
    validate_alias(name)
    if not isinstance(seed, Query) or not callable(step):
        raise SelectJoinError("recursive_cte() requires a seed query and a step(table) function.")
    schema = seed.schema
    if not schema:
        raise SelectJoinError("Recursive seeds require known, explicitly selected output columns.")
    physical = exp.to_table(name)
    physical.meta["selectjoin_schema"] = schema
    current = Table(physical, seed.dialect)
    result = step(current)
    if not isinstance(result, Query):
        raise SelectJoinError("Recursive step must return a query.")
    if len(result.to_expression().named_selects) != len(schema):
        raise SelectJoinError("Recursive seed and step must have the same output column count.")
    union = seed.to_expression().union(result.to_expression(), distinct=distinct)
    return Query.from_(name, dialect=seed.dialect).with_(name, as_=union, recursive=True)


def unnest(value, *, alias="items", column="value", ordinality=False):
    validate_alias(alias)
    validate_alias(column)
    node = exp.Unnest(
        expressions=[expression(value)],
        alias=exp.TableAlias(this=exp.to_identifier(alias), columns=[exp.to_identifier(column)]),
    )
    if ordinality:
        node.set("offset", exp.to_identifier("ordinality"))
    return Table(node)


def pivot(query, *, by, values, metrics):
    if not metrics or not values:
        raise SelectJoinError("pivot() requires explicit values and named aggregate metrics.")
    aggregates = [expression(value).as_(name, quoted=True) for name, value in metrics.items()]
    if any(not node.find(exp.AggFunc) for node in aggregates):
        raise SelectJoinError("Pivot metrics must be aggregate expressions.")
    field = exp.to_column(by) if isinstance(by, str) else expression(by)
    constants = [expression(value) for value in values]
    if any(not isinstance(value, (exp.Literal, exp.Null, exp.Boolean)) for value in constants):
        raise SelectJoinError("Pivot values must be explicit literal constants.")
    parser = Dialect.get_or_raise(query.dialect or "duckdb").parser_class
    identify = parser.IDENTIFY_PIVOT_STRINGS
    prefixed = parser.PREFIXED_PIVOT_COLUMNS
    names = [
        exp.to_identifier(
            "_".join(reversed(parts) if prefixed else parts),
            quoted=True,
        )
        for value in constants
        for metric in metrics
        for parts in [(value.sql() if identify else value.alias_or_name, metric)]
    ]
    if len({name.name for name in names}) != len(names):
        raise SelectJoinError("Pivot values and metrics must produce unique column names.")
    node = exp.Pivot(
        expressions=aggregates,
        fields=[exp.In(this=field, expressions=constants)],
        columns=names,
        identify_pivot_strings=identify,
        prefixed_pivot_columns=prefixed,
        pivot_column_naming=parser.PIVOT_COLUMN_NAMING,
    )
    relation = query.as_("pivot_input")
    relation.set("pivots", [node])
    return Relation.from_expression(exp.select("*").from_(relation), dialect=query.dialect)


def unpivot(query, columns, *, value="value", name="name", include_nulls=False):
    if not columns:
        raise SelectJoinError("unpivot() requires column names.")
    validate_alias(value)
    validate_alias(name)
    relation = query.as_("unpivot_input")
    relation.set(
        "pivots",
        [
            exp.Pivot(
                unpivot=True,
                include_nulls=include_nulls,
                expressions=[exp.to_identifier(value, quoted=True)],
                fields=[
                    exp.In(
                        this=exp.to_identifier(name, quoted=True),
                        expressions=[exp.column(col, quoted=True) for col in columns],
                    )
                ],
            )
        ],
    )
    return Relation.from_expression(exp.select("*").from_(relation), dialect=query.dialect)
