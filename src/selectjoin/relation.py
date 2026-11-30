"""Python expressions and ordered relational transformations."""

import inspect
from dataclasses import dataclass
from pathlib import Path

from sqlglot import exp

from .api import SelectJoinError, literal
from .query import Query


def expression(value):
    """Strings here are literal values. Explicit sql() expressions remain supported."""
    if isinstance(value, Expr):
        return value.to_expression()
    return value.copy() if isinstance(value, exp.Expression) else literal(value)


# How tightly each SQL operator binds; anything not listed (columns, literals,
# function calls, casts) never needs parentheses.
_PRECEDENCE = {
    exp.Or: 1,
    exp.And: 2,
    exp.Not: 3,
    **dict.fromkeys((exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is), 4),
    **dict.fromkeys((exp.Like, exp.ILike, exp.In, exp.Between), 4),
    **dict.fromkeys((exp.Add, exp.Sub, exp.DPipe), 5),
    **dict.fromkeys((exp.Mul, exp.Div, exp.Mod), 6),
    exp.Neg: 7,
    exp.Pow: 8,
}
# a - (b - c) and a / (b * c) need their right-hand grouping kept.
_NOT_ASSOCIATIVE = (exp.Sub, exp.Div, exp.Mod, exp.Pow, exp.Neg, exp.Not)


def _grouped(operand, parent, *, right):
    """Wrap an operand in parentheses when SQL would otherwise regroup it."""
    inner = _PRECEDENCE.get(type(operand))
    outer = _PRECEDENCE.get(parent)
    if inner is None or outer is None:
        return operand
    comparison = outer == 4
    needs = inner < outer or (
        inner == outer
        and (comparison or parent is exp.Pow or (right and parent in _NOT_ASSOCIATIVE))
    )
    return exp.Paren(this=operand) if needs else operand


@dataclass(frozen=True, eq=False)
class Expr:
    tree: exp.Expression

    def to_expression(self):
        return self.tree.copy()

    def sql(self, *, dialect=None, pretty=False):
        from sqlglot.errors import ErrorLevel

        from .capabilities import validate_features
        from .function_registry import lower_functions

        tree = lower_functions(self.to_expression(), dialect)
        validate_features(tree, dialect)
        return tree.sql(dialect=dialect, pretty=pretty, unsupported_level=ErrorLevel.RAISE)

    def __bool__(self):
        raise SelectJoinError(
            "SQL expressions have no Python truth value. Use &, |, and ~ instead of and/or/not."
        )

    def _binary(self, other, operation):
        # Python has already applied operator precedence to build this tree. SQL text
        # needs the grouping written out, or a * (b - c) would print as a * b - c.
        return Expr(
            operation(
                this=_grouped(self.to_expression(), operation, right=False),
                expression=_grouped(expression(other), operation, right=True),
            )
        )

    def __add__(self, other):
        return self._binary(other, exp.Add)

    def __sub__(self, other):
        return self._binary(other, exp.Sub)

    def __mul__(self, other):
        return self._binary(other, exp.Mul)

    def __truediv__(self, other):
        return self._binary(other, exp.Div)

    def __mod__(self, other):
        return self._binary(other, exp.Mod)

    def __rmod__(self, other):
        return Expr(expression(other))._binary(self, exp.Mod)

    def __pow__(self, other):
        return self._binary(other, exp.Pow)

    def __rpow__(self, other):
        return Expr(expression(other))._binary(self, exp.Pow)

    def __neg__(self):
        return Expr(exp.Neg(this=_grouped(self.to_expression(), exp.Neg, right=True)))

    def __abs__(self):
        return Expr(exp.Abs(this=self.to_expression()))

    def __gt__(self, other):
        return self._binary(other, exp.GT)

    def __ge__(self, other):
        return self._binary(other, exp.GTE)

    def __lt__(self, other):
        return self._binary(other, exp.LT)

    def __le__(self, other):
        return self._binary(other, exp.LTE)

    def __eq__(self, other):
        return self.is_null() if other is None else self._binary(other, exp.EQ)

    def __ne__(self, other):
        return ~self.is_null() if other is None else self._binary(other, exp.NEQ)

    def __and__(self, other):
        return Expr(exp.and_(self.to_expression(), expression(other)))

    def __or__(self, other):
        return Expr(exp.or_(self.to_expression(), expression(other)))

    def __invert__(self):
        return Expr(exp.Not(this=_grouped(self.to_expression(), exp.Not, right=True)))

    def __radd__(self, other):
        return Expr(expression(other))._binary(self, exp.Add)

    def __rsub__(self, other):
        return Expr(expression(other))._binary(self, exp.Sub)

    def __rmul__(self, other):
        return Expr(expression(other))._binary(self, exp.Mul)

    def __rtruediv__(self, other):
        return Expr(expression(other))._binary(self, exp.Div)

    def is_null(self):
        return Expr(exp.Is(this=self.to_expression(), expression=exp.Null()))

    def is_not_null(self):
        return ~self.is_null()

    def as_(self, name):
        if not isinstance(name, str) or not name:
            raise SelectJoinError("Column aliases must be non-empty strings.")
        return Expr(self.to_expression().unalias().as_(name, quoted=True))

    def over(self, *, partition_by=(), order_by=(), frame=None, window=None):
        """Build an explicitly partitioned/ordered SQL window expression."""
        if window is not None:
            if not isinstance(window, str) or not window:
                raise SelectJoinError("Named windows require a non-empty name.")
            if partition_by or order_by or frame is not None:
                raise SelectJoinError("Use a named window or inline window options, not both.")
        keys = (partition_by,) if isinstance(partition_by, (str, Expr)) else tuple(partition_by)
        order = (order_by,) if isinstance(order_by, (str, Expr)) else tuple(order_by)

        def value(item):
            return exp.to_column(item) if isinstance(item, str) else expression(item)

        casts = []
        node = self.to_expression()
        while isinstance(node, exp.Cast):
            casts.append(node)
            node = node.this
        if not isinstance(
            node, (exp.AggFunc, exp.RowNumber, exp.Filter, exp.WithinGroup, exp.Anonymous)
        ):
            raise SelectJoinError("over() applies to aggregate or window functions.")
        if frame is not None:
            from .expressions import Frame

            if not isinstance(frame, Frame):
                raise SelectJoinError(
                    "frame must be rows_between(), range_between(), or groups_between()."
                )
        window = exp.Window(
            this=node,
            partition_by=[value(item) for item in keys],
            order=exp.Order(
                expressions=[
                    node if isinstance(node := value(item), exp.Ordered) else exp.Ordered(this=node)
                    for item in order
                ]
            )
            if order
            else None,
            spec=frame.to_expression() if frame is not None else None,
            alias=exp.to_identifier(window, quoted=True) if window is not None else None,
        )
        for cast in reversed(casts):
            cast.set("this", window)
            window = cast
        return Expr(window)

    def isin(self, values):
        if isinstance(values, Query):
            values._single_output()
            return Expr(exp.In(this=self.to_expression(), query=values.to_expression().subquery()))
        if isinstance(values, (str, bytes)):
            raise SelectJoinError("isin() takes a collection of values or a one-column query.")
        values = list(values)
        if not values:
            return Expr(exp.false())
        return Expr(
            exp.In(this=self.to_expression(), expressions=[expression(item) for item in values])
        )

    def notin(self, values):
        return ~self.isin(values)

    def between(self, low, high):
        return Expr(
            exp.Between(this=self.to_expression(), low=expression(low), high=expression(high))
        )

    def like(self, pattern, *, escape=None):
        node = exp.Like(this=self.to_expression(), expression=expression(pattern))
        if escape is not None:
            if not isinstance(escape, str) or len(escape) != 1:
                raise SelectJoinError("LIKE escape must be one character.")
            node = exp.Escape(this=node, expression=expression(escape))
        return Expr(node)

    def ilike(self, pattern):
        return Expr(exp.ILike(this=self.to_expression(), expression=expression(pattern)))

    def null_safe_eq(self, other):
        return self._binary(other, exp.NullSafeEQ)

    def coalesce(self, *values):
        from .functions import coalesce

        return coalesce(self, *values)

    def nullif(self, other):
        return self._binary(other, exp.Nullif)

    def if_else(self, true, false):
        from .expressions import if_else

        return if_else(self, true, false)

    def filter_where(self, predicate):
        if isinstance(predicate, str):
            raise SelectJoinError("Aggregate predicates require expressions; use fn.raw() for SQL.")
        tree = self.to_expression().unalias()
        casts = []
        while isinstance(tree, exp.Cast):
            casts.append(tree)
            tree = tree.this
        if not isinstance(tree, (exp.AggFunc, exp.WithinGroup)):
            raise SelectJoinError("filter_where() applies to aggregates before over().")
        filtered = exp.Filter(this=tree, expression=exp.Where(this=expression(predicate)))
        for cast in reversed(casts):
            cast.set("this", filtered)
            filtered = cast
        return Expr(filtered)

    def sum(self, *, distinct=False, where=None):
        from .functions import sum

        return sum(self, distinct=distinct, where=where)

    def mean(self):
        return Expr(exp.Avg(this=self.to_expression()))

    avg = mean

    def min(self):
        return Expr(exp.Min(this=self.to_expression()))

    def max(self):
        return Expr(exp.Max(this=self.to_expression()))

    def count(self, *, distinct=False, where=None):
        from .functions import count

        return count(self, distinct=distinct, where=where)

    def lower(self):
        return Expr(exp.Lower(this=self.to_expression()))

    def upper(self):
        return Expr(exp.Upper(this=self.to_expression()))

    def length(self):
        return Expr(exp.Length(this=self.to_expression()))

    def substring(self, start, length=None):
        from .functions import substring

        return substring(self, start, length)

    def replace(self, old, new):
        from .functions import replace

        return replace(self, old, new)

    def contains(self, needle):
        from .functions import contains

        return contains(self, needle)

    def round(self, decimals=0):
        from .functions import round

        return round(self, decimals)

    def abs(self):
        return abs(self)

    def json_get(self, path, *, scalar=False):
        from .functions import json_get

        return json_get(self, path, scalar=scalar)

    def array_get(self, index, *, safe=False):
        from .functions import array_get

        return array_get(self, index, safe=safe)

    def field(self, name):
        from .functions import struct_field

        return struct_field(self, name)

    def trim(self):
        return Expr(exp.Trim(this=self.to_expression()))

    def trim_spaces(self):
        from .functions import trim_spaces

        return trim_spaces(self)

    def lowercase_text(self):
        return self.lower()

    def uppercase_text(self):
        return self.upper()

    def replace_empty_strings_with_null(self):
        return self.nullif("")

    def replace_nulls(self, value):
        return self.coalesce(value)

    def normalize_text(self, *, case="lower", blanks_as_null=True):
        """Trim, normalize case, and optionally convert blank text to NULL."""
        from .presets import _normalized

        return Expr(_normalized(self, case=case, blanks_as_null=blanks_as_null))

    def fill_missing(self, value):
        """Replace NULL with a literal value or expression."""
        return Expr(exp.Coalesce(this=self.to_expression(), expressions=[expression(value)]))

    def safe_divide(self, denominator):
        """Floating-point ratio; zero or NULL denominators produce NULL."""
        return Expr(
            exp.Div(
                this=exp.Cast(this=self.to_expression(), to=exp.DataType.build("DOUBLE")),
                expression=exp.Nullif(this=expression(denominator), expression=exp.convert(0)),
            )
        )

    def cast(self, dtype):
        return Expr(exp.Cast(this=self.to_expression(), to=exp.DataType.build(dtype)))

    def asc(self, *, nulls_first=None):
        return Expr(exp.Ordered(this=self.to_expression(), desc=False, nulls_first=nulls_first))

    def desc(self, *, nulls_first=None):
        return Expr(exp.Ordered(this=self.to_expression(), desc=True, nulls_first=nulls_first))


class Columns:
    """Use .c.name or .c['a name'] for output columns."""

    def __init__(self, qualifier=None):
        self._qualifier = qualifier

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]

    def __getitem__(self, name):
        if not isinstance(name, str) or not name:
            raise SelectJoinError("Column names must be non-empty strings.")
        node = exp.column(name, table=self._qualifier, quoted=True)
        frame = inspect.currentframe().f_back
        while frame and Path(frame.f_code.co_filename).parent == Path(__file__).parent:
            frame = frame.f_back
        if frame:
            node.meta["selectjoin_location"] = (frame.f_code.co_filename, frame.f_lineno)
        del frame
        return Expr(node)


class Relation(Query):
    """Each operation sees the previous result; advanced SQL uses Query/native ASTs."""

    @property
    def c(self) -> Columns:
        return Columns()

    def _input(self):
        return Query.from_(self.as_("__sj_step"), dialect=self.dialect)

    def _result(self, query):
        return Relation.from_expression(query.to_expression(), dialect=self.dialect)

    def _value(self, value):
        return expression(value(self) if callable(value) else value)

    def select(self, *columns, **named):
        outputs = [
            exp.Star()
            if isinstance(value, str) and value == "*"
            else exp.column(value, quoted=True)
            if isinstance(value, str)
            else self._value(value)
            for value in columns
        ]
        return self._result(
            self._input().select(
                *outputs, **{key: self._value(value) for key, value in named.items()}
            )
        )

    def where(self, *conditions):
        if not conditions:
            raise SelectJoinError("where() requires a SQL expression or row callback.")
        if any(isinstance(value, str) for value in conditions):
            raise SelectJoinError("Pipeline where() takes expressions; use sql(...) for SQL text.")
        return self._result(self._input().where(*[self._value(value) for value in conditions]))

    def derive(self, **attributes):
        known = self.schema
        if known and set(attributes) & known.keys():
            raise SelectJoinError(
                "derive() adds new columns; use select() to replace output columns."
            )
        return self._result(
            self._input().derive(**{key: self._value(value) for key, value in attributes.items()})
        )

    def aggregate(self, *, by=(), **metrics):
        keys = (by,) if isinstance(by, str) else tuple(by)
        groups = [
            exp.column(value, quoted=True) if isinstance(value, str) else self._value(value)
            for value in keys
        ]
        return self._result(
            self._input().aggregate(
                by=groups, **{key: self._value(value) for key, value in metrics.items()}
            )
        )

    def limit(self, count):
        return self._result(self._input().limit(count))

    def offset(self, count):
        return self._result(self._input().offset(count))

    def distinct(self):
        return self._result(self._input().distinct())

    def order_by(self, *keys):
        values = [
            exp.column(value, quoted=True) if isinstance(value, str) else self._value(value)
            for value in keys
        ]
        return self._result(self._input().order_by(*values))

    def group_by(self, *keys):
        raise SelectJoinError(
            "Use aggregate(by=..., **metrics) in a pipeline. Query supports SQL clauses."
        )

    def having(self, *conditions):
        raise SelectJoinError("Filter aggregate outputs with where() in a pipeline.")

    def join(self, other, *, on, how="inner", columns=None):
        from .sql_api import Table

        if isinstance(other, Table):
            other = other.pipeline()
        if not isinstance(other, Query):
            raise SelectJoinError("Pipeline join() requires another query.")
        left, right = Columns("left_input"), Columns("right_input")
        condition = expression(on(left, right) if callable(on) else on)
        result = Query.from_(self.as_("left_input"), dialect=self.dialect).join(
            other.as_("right_input"), on=condition, how=how
        )
        if columns is not None:
            outputs = columns(left, right) if callable(columns) else columns
            result = result.select(**{key: expression(value) for key, value in outputs.items()})
        return self._result(result)

    def join_lateral(self, other, *, alias, on=None, how="inner"):
        from .sql_api import Table

        left = Table(self.as_("left_input"), self.dialect)
        query = other(left) if callable(other) else other
        return self._result(
            Query.from_(left.to_expression(), dialect=self.dialect).join_lateral(
                query, alias=alias, on=on, how=how
            )
        )

    def union(self, other, *, distinct=True):
        from .sql_api import Table

        if isinstance(other, Table):
            other = other.pipeline()
        return self._result(self._input().union(other, distinct=distinct))

    def intersect(self, other, *, distinct=True):
        from .sql_api import Table

        if isinstance(other, Table):
            other = other.pipeline()
        return self._result(self._input().intersect(other, distinct=distinct))

    def except_(self, other, *, distinct=True):
        from .sql_api import Table

        if isinstance(other, Table):
            other = other.pipeline()
        return self._result(self._input().except_(other, distinct=distinct))

    def apply(self, component, *args, **kwargs):
        result = component(self, *args, **kwargs)
        if not isinstance(result, Query):
            raise SelectJoinError("An applied component must return a Query.")
        return self._result(result)

    def with_(self, *args, **kwargs):
        raise SelectJoinError("Use ctx.query() references or Query/native ASTs for explicit CTEs.")
