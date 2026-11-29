"""Composable SQL expressions. Python strings are values; use col() for columns."""

from sqlglot import exp
from sqlglot.jsonpath import parse as parse_json_path

from .api import SelectJoinError, column, sql
from .expressions import case as case
from .expressions import if_else
from .function_registry import function_name
from .functions_legacy import legacy as legacy
from .relation import Expr, expression


def col(name, *, table=None) -> Expr:
    return Expr(column(name, table=table))


def lit(value) -> Expr:
    return Expr(expression(value))


def raw(text, *, dialect=None) -> Expr:
    return Expr(sql(text, dialect=dialect))


def call(name, *values) -> Expr:
    return Expr(
        exp.Anonymous(this=function_name(name), expressions=[expression(v) for v in values])
    )


def _unary(cls, value):
    return Expr(cls(this=expression(value)))


def _aggregate(cls, value, *, distinct=False, where=None):
    node = expression(value)
    if distinct:
        node = exp.Distinct(expressions=[node])
    result = Expr(cls(this=node))
    return result.filter_where(where) if where is not None else result


def sum(value, *, distinct=False, where=None, dialect=None) -> Expr:
    return _aggregate(exp.Sum, value, distinct=distinct, where=where)


def avg(value, *, distinct=False, where=None, dialect=None) -> Expr:
    return _aggregate(exp.Avg, value, distinct=distinct, where=where)


mean = avg


def min(value, *, where=None, dialect=None) -> Expr:
    return _aggregate(exp.Min, value, where=where)


def max(value, *, where=None, dialect=None) -> Expr:
    return _aggregate(exp.Max, value, where=where)


def count(value=None, *, distinct=False, where=None, dialect=None) -> Expr:
    if distinct and value is None:
        raise SelectJoinError("count(distinct=True) requires an expression.")
    return _aggregate(
        exp.Count, exp.Star() if value is None else value, distinct=distinct, where=where
    )


def sum_if(value, condition, *, dialect=None) -> Expr:
    return sum(if_else(condition, value, 0))


def count_if(condition) -> Expr:
    return count(if_else(condition, 1, None))


def coalesce(*values) -> Expr:
    if len(values) < 2:
        raise SelectJoinError("coalesce() requires at least two values.")
    return Expr(
        exp.Coalesce(this=expression(values[0]), expressions=[expression(v) for v in values[1:]])
    )


def nullif(value, other) -> Expr:
    return Expr(exp.Nullif(this=expression(value), expression=expression(other)))


def null_safe_eq(value, other) -> Expr:
    return Expr(exp.NullSafeEQ(this=expression(value), expression=expression(other)))


def cast(value, to, *, dialect=None) -> Expr:
    return Expr(exp.Cast(this=expression(value), to=exp.DataType.build(to, dialect=dialect)))


def try_cast(value, to, *, dialect=None) -> Expr:
    return Expr(exp.TryCast(this=expression(value), to=exp.DataType.build(to, dialect=dialect)))


def safe_divide(value, denominator) -> Expr:
    return lit(value).safe_divide(denominator)


def lower(value, *, dialect=None) -> Expr:
    return _unary(exp.Lower, value)


def upper(value) -> Expr:
    return _unary(exp.Upper, value)


def trim(value, *, dialect=None) -> Expr:
    return _unary(exp.Trim, value)


def trim_spaces(value) -> Expr:
    """Remove leading/trailing ASCII spaces; leave tabs, newlines and inner spaces intact."""
    return Expr(exp.Trim(this=expression(value), expression=exp.convert(" ")))


def lowercase_text(value) -> Expr:
    """Lowercase only; no trimming or replacement of empty strings."""
    return lower(value)


def uppercase_text(value) -> Expr:
    """Uppercase only; no trimming or replacement of empty strings."""
    return upper(value)


def replace_empty_strings_with_null(value) -> Expr:
    """Replace exactly '' with SQL NULL; do not trim or change case."""
    return nullif(value, "")


def replace_nulls(value, replacement) -> Expr:
    """Replace SQL NULL only; keep empty strings and all other values."""
    return coalesce(value, replacement)


def length(value) -> Expr:
    return _unary(exp.Length, value)


def concat(*values) -> Expr:
    if not values:
        raise SelectJoinError("concat() requires values.")
    # Explicit NULL propagation rather than each engine's CONCAT default.
    return Expr(
        exp.Concat(
            expressions=[expression(cast(v, "TEXT")) for v in values],
            safe=True,
            coalesce=False,
        )
    )


def substring(value, start, length=None) -> Expr:
    return Expr(
        exp.Substring(
            this=expression(value),
            start=expression(start),
            length=expression(length) if length is not None else None,
        )
    )


def replace(value, old, new) -> Expr:
    return Expr(
        exp.Replace(this=expression(value), expression=expression(old), replacement=expression(new))
    )


def contains(value, needle) -> Expr:
    return Expr(
        exp.GT(
            this=exp.StrPosition(this=expression(value), substr=expression(needle)),
            expression=exp.convert(0),
        )
    )


def regex_like(value, pattern) -> Expr:
    return Expr(
        exp.RegexpLike(this=expression(value), expression=expression(pattern), full_match=False)
    )


def regex_replace(value, pattern, replacement) -> Expr:
    return Expr(
        exp.RegexpReplace(
            this=expression(value),
            expression=expression(pattern),
            replacement=expression(replacement),
            single_replace=False,
        )
    )


def regex_extract(value, pattern, group=0) -> Expr:
    if type(group) is not int or group < 0:
        raise SelectJoinError("Regex group must be a non-negative integer.")
    node = exp.RegexpExtract(
        this=expression(value), expression=expression(pattern), group=exp.convert(group)
    )
    node.meta["selectjoin_regex_extract"] = True
    return Expr(node)


def split(value, delimiter) -> Expr:
    node = exp.Split(this=expression(value), expression=expression(delimiter))
    node.meta["selectjoin_split"] = True
    return Expr(node)


def lpad(value, width, fill=" ") -> Expr:
    return Expr(
        exp.Pad(
            this=expression(value),
            expression=expression(width),
            fill_pattern=expression(fill),
            is_left=True,
        )
    )


def rpad(value, width, fill=" ") -> Expr:
    return Expr(
        exp.Pad(
            this=expression(value),
            expression=expression(width),
            fill_pattern=expression(fill),
            is_left=False,
        )
    )


def abs(value) -> Expr:
    return _unary(exp.Abs, value)


def round(value, decimals=0) -> Expr:
    node = exp.Round(this=expression(value), decimals=expression(decimals))
    node.meta["selectjoin_round"] = True
    return Expr(node)


def ceil(value) -> Expr:
    return _unary(exp.Ceil, value)


def floor(value) -> Expr:
    return _unary(exp.Floor, value)


def sqrt(value) -> Expr:
    return _unary(exp.Sqrt, value)


def ln(value) -> Expr:
    return _unary(exp.Ln, value)


def log(value, base=10) -> Expr:
    if isinstance(base, (int, float)) and (base <= 0 or base == 1):
        raise SelectJoinError("Logarithm base must be positive and different from one.")
    return ln(value).safe_divide(ln(base))


def power(value, exponent) -> Expr:
    return Expr(exp.Pow(this=expression(value), expression=expression(exponent)))


def greatest(*values) -> Expr:
    if not values:
        raise SelectJoinError("greatest() requires values.")
    return Expr(
        exp.Greatest(
            this=expression(values[0]),
            expressions=[expression(v) for v in values[1:]],
            ignore_nulls=True,
        )
    )


def least(*values) -> Expr:
    if not values:
        raise SelectJoinError("least() requires values.")
    return Expr(
        exp.Least(
            this=expression(values[0]),
            expressions=[expression(v) for v in values[1:]],
            ignore_nulls=True,
        )
    )


def _unit(unit):
    allowed = {
        "year",
        "quarter",
        "month",
        "week",
        "day",
        "hour",
        "minute",
        "second",
        "millisecond",
        "microsecond",
        "dow",
        "doy",
        "epoch",
    }
    if not isinstance(unit, str) or unit.lower() not in allowed:
        raise SelectJoinError(f"Unsupported temporal unit {unit!r}.")
    return exp.Var(this=unit.upper())


def date_trunc(unit, value) -> Expr:
    if str(unit).lower() in {"dow", "doy", "epoch"}:
        raise SelectJoinError("date_trunc() requires a calendar/time precision unit.")
    return Expr(exp.TimestampTrunc(this=expression(value), unit=_unit(unit)))


def extract(unit, value) -> Expr:
    return Expr(exp.Extract(this=_unit(unit), expression=expression(value)))


def date_add(value, amount, *, unit="day") -> Expr:
    if str(unit).lower() not in {"year", "quarter", "month", "week", "day"}:
        raise SelectJoinError(
            "date_add() requires a date unit; use timestamp_add() for time units."
        )
    if str(unit).lower() == "quarter":
        amount, unit = lit(amount) * 3, "month"
    added = exp.TsOrDsAdd(
        this=expression(value),
        expression=expression(amount),
        unit=_unit(unit),
        return_type=exp.DataType.build("DATE"),
    )
    return Expr(exp.Cast(this=added, to=exp.DataType.build("DATE")))


def timestamp_add(value, amount, *, unit="second") -> Expr:
    if str(unit).lower() in {"dow", "doy", "epoch"}:
        raise SelectJoinError("timestamp_add() requires a calendar/time unit.")
    if str(unit).lower() == "quarter":
        amount, unit = lit(amount) * 3, "month"
    return Expr(
        exp.TsOrDsAdd(
            this=expression(value),
            expression=expression(amount),
            unit=_unit(unit),
            return_type=exp.DataType.build("TIMESTAMP"),
        )
    )


def date_diff(start, end, *, unit="day") -> Expr:
    unit = str(unit).lower()
    if unit not in {"year", "quarter", "month", "week", "day"}:
        raise SelectJoinError(
            "date_diff() requires a date unit; use timestamp_diff() for time units."
        )
    start, end = cast(start, "DATE"), cast(end, "DATE")
    years = extract("year", end) - extract("year", start)
    if unit == "year":
        return years.cast("BIGINT")
    if unit == "month":
        return (years * 12 + extract("month", end) - extract("month", start)).cast("BIGINT")
    if unit == "quarter":
        return (
            years * 4
            + floor((extract("month", end) - 1) / 3)
            - floor((extract("month", start) - 1) / 3)
        ).cast("BIGINT")
    days = Expr(exp.DateDiff(this=expression(end), expression=expression(start), unit=_unit("day")))
    if unit == "week":
        return if_else(days >= 0, floor(days.safe_divide(7)), ceil(days.safe_divide(7))).cast(
            "BIGINT"
        )
    return days


def timestamp_diff(start, end, *, unit="second") -> Expr:
    unit = str(unit).lower()
    if unit in {"year", "quarter", "month", "week", "day"}:
        return date_diff(start, end, unit=unit)
    if unit not in {"hour", "minute", "second", "millisecond", "microsecond"}:
        raise SelectJoinError("timestamp_diff() requires a calendar/time unit.")
    return Expr(
        exp.DateDiff(
            this=expression(date_trunc(unit, end)),
            expression=expression(date_trunc(unit, start)),
            unit=_unit(unit),
        )
    )


def parse_date(value, format="%Y-%m-%d") -> Expr:
    return Expr(exp.StrToDate(this=expression(value), format=expression(format)))


def parse_timestamp(value, format="%Y-%m-%d %H:%M:%S") -> Expr:
    return Expr(exp.StrToTime(this=expression(value), format=expression(format)))


def format_date(value, format="%Y-%m-%d") -> Expr:
    return Expr(exp.TimeToStr(this=expression(value), format=expression(format)))


def at_timezone(value, zone) -> Expr:
    return Expr(exp.AtTimeZone(this=expression(value), zone=expression(zone)))


def row_number() -> Expr:
    return Expr(exp.RowNumber())


def rank() -> Expr:
    return Expr(exp.Rank())


def dense_rank() -> Expr:
    return Expr(exp.DenseRank())


def percent_rank() -> Expr:
    return Expr(exp.PercentRank())


def cume_dist() -> Expr:
    return Expr(exp.CumeDist())


def _offset(value, cls, offset, default):
    if type(offset) is not int or offset < 0:
        raise SelectJoinError("Window offset must be a non-negative integer.")
    return Expr(
        cls(this=expression(value), offset=exp.convert(offset), default=expression(default))
    )


def lag(value, *, offset=1, default=None) -> Expr:
    return _offset(value, exp.Lag, offset, default)


def lead(value, *, offset=1, default=None) -> Expr:
    return _offset(value, exp.Lead, offset, default)


def first_value(value) -> Expr:
    return _unary(exp.FirstValue, value)


def last_value(value) -> Expr:
    return _unary(exp.LastValue, value)


def nth_value(value, n) -> Expr:
    if type(n) is not int or n < 1:
        raise SelectJoinError("nth_value position must be a positive integer.")
    return Expr(exp.NthValue(this=expression(value), offset=exp.convert(n)))


def ntile(buckets) -> Expr:
    if type(buckets) is not int or buckets < 1:
        raise SelectJoinError("ntile buckets must be a positive integer.")
    return Expr(exp.Ntile(this=exp.convert(buckets)))


def array_agg(value, *, distinct=False, where=None) -> Expr:
    return _aggregate(exp.ArrayAgg, value, distinct=distinct, where=where)


def string_agg(value, separator=",", *, distinct=False, order_by=(), where=None) -> Expr:
    node = expression(value)
    if distinct:
        node = exp.Distinct(expressions=[node])
    keys = [order_by] if isinstance(order_by, (str, Expr, exp.Expression)) else list(order_by)
    if keys:
        node = exp.Order(
            this=node,
            expressions=[
                v
                if isinstance(
                    v := exp.to_column(key) if isinstance(key, str) else expression(key),
                    exp.Ordered,
                )
                else exp.Ordered(this=v)
                for key in keys
            ],
        )
    result = Expr(exp.GroupConcat(this=node, separator=expression(separator)))
    return result.filter_where(where) if where is not None else result


def percentile(value, fraction, *, discrete=False) -> Expr:
    if isinstance(fraction, (int, float)) and (
        isinstance(fraction, bool) or not 0 <= fraction <= 1
    ):
        raise SelectJoinError("Percentile fraction must lie between zero and one.")
    node = (exp.PercentileDisc if discrete else exp.PercentileCont)(this=expression(fraction))
    return Expr(
        exp.WithinGroup(
            this=node, expression=exp.Order(expressions=[exp.Ordered(this=expression(value))])
        )
    )


def median(value) -> Expr:
    return _unary(exp.Median, value)


def stddev(value, *, sample=True) -> Expr:
    return _unary(exp.StddevSamp if sample else exp.StddevPop, value)


def variance(value, *, sample=True) -> Expr:
    return _unary(exp.Variance if sample else exp.VariancePop, value)


def bool_and(value) -> Expr:
    return _unary(exp.LogicalAnd, value)


def bool_or(value) -> Expr:
    return _unary(exp.LogicalOr, value)


def array(*values) -> Expr:
    return Expr(exp.Array(expressions=[expression(value) for value in values]))


def array_get(value, index, *, safe=False) -> Expr:
    if isinstance(index, (int, bool)) and (type(index) is not int or index < 0):
        raise SelectJoinError("Array indexes are zero-based non-negative integers or expressions.")
    if type(safe) is not bool:
        raise SelectJoinError("safe must be a boolean.")
    return Expr(
        exp.Bracket(this=expression(value), expressions=[expression(index)], offset=0, safe=safe)
    )


def array_length(value) -> Expr:
    return _unary(exp.ArraySize, value)


def array_contains(value, item) -> Expr:
    return Expr(exp.ArrayContains(this=expression(value), expression=expression(item)))


def array_concat(*values) -> Expr:
    if not values:
        raise SelectJoinError("array_concat() requires values.")
    return Expr(
        exp.ArrayConcat(this=expression(values[0]), expressions=[expression(v) for v in values[1:]])
    )


def struct(**fields) -> Expr:
    if not fields:
        raise SelectJoinError("struct() requires named fields.")
    return Expr(
        exp.Struct(
            expressions=[
                exp.PropertyEQ(
                    this=exp.to_identifier(name, quoted=True), expression=expression(value)
                )
                for name, value in fields.items()
            ]
        )
    )


def struct_field(value, name) -> Expr:
    if not isinstance(name, str) or not name:
        raise SelectJoinError("Struct field names must be non-empty strings.")
    return Expr(exp.Dot(this=expression(value), expression=exp.to_identifier(name, quoted=True)))


def json_get(value, path, *, scalar=False) -> Expr:
    if not isinstance(path, str):
        raise SelectJoinError("JSON paths must be strings.")
    try:
        parsed = parse_json_path(path)
    except Exception as error:
        raise SelectJoinError(f"Invalid JSON path {path!r}.") from error
    node = (exp.JSONExtractScalar if scalar else exp.JSONExtract)(
        this=expression(value), expression=parsed
    )
    node.meta["selectjoin_json_get"] = True
    return Expr(node)


def param(name, *, dtype=None) -> Expr:
    if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
        raise SelectJoinError("Parameter names must be public identifiers.")
    result = Expr(exp.Placeholder(this=name))
    return result.cast(dtype) if dtype else result


__all__ = [
    name
    for name, value in globals().items()
    if callable(value)
    and not name.startswith("_")
    and name
    not in {
        "Expr",
        "SelectJoinError",
        "expression",
        "column",
        "sql",
        "parse_json_path",
        "function_name",
    }
]
__all__.append("legacy")
