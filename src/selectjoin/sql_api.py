"""SQL-shaped, immutable authoring over the existing query compiler."""

import re
from dataclasses import dataclass

from sqlglot import exp

from .api import _ACTIVE_CONTEXT, SelectJoinError
from .query import Query
from .relation import Columns, Expr, expression


def validate_alias(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        raise SelectJoinError("Step/table aliases must be simple SQL identifiers.")
    if name.lower().startswith("__sj_"):
        raise SelectJoinError("Aliases beginning '__sj_' are reserved for compilation.")


@dataclass(frozen=True)
class Table:
    """A declared input or named query step, with scoped column expressions."""

    _relation: exp.Table | exp.Subquery
    _dialect: str | None = None

    @property
    def c(self):
        """Use .c['name'] for column names that collide with Table methods."""
        return Columns(self._relation.alias_or_name)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self.c[name]

    def to_expression(self):
        return self._relation.copy()

    def alias(self, name):
        validate_alias(name)
        relation = self.to_expression()
        relation.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
        return Table(relation, self._dialect)

    def pipeline(self, *columns):
        """Start ordered operations; supply output names when a schema is unknown."""
        from .relation import Relation

        query = Query.from_(self.to_expression(), dialect=self._dialect)
        if columns:
            query = query.select(
                *[self.c[name] if isinstance(name, str) else name for name in columns]
            )
        return Relation.from_expression(query, dialect=self._dialect)

    def _output_value(self, value):
        """Scoped columns become output columns at an ordered operation boundary."""
        if callable(value):
            return lambda rows: self._output_value(value(rows))
        if hasattr(value, "to_expression"):
            value = value.to_expression()
        if isinstance(value, exp.Expression):
            value = value.copy()
            for column in value.find_all(exp.Column):
                if column.table == self._relation.alias_or_name:
                    column.set("table", None)
            return value
        return value

    def select(self, *columns, **named):
        return self.pipeline().select(
            *[self._output_value(value) for value in columns],
            **{name: self._output_value(value) for name, value in named.items()},
        )

    def where(self, *conditions):
        return self.pipeline().where(*[self._output_value(value) for value in conditions])

    def derive(self, **attributes):
        return self.pipeline().derive(
            **{name: self._output_value(value) for name, value in attributes.items()}
        )

    def aggregate(self, *, by=(), **metrics):
        keys = (by,) if isinstance(by, (str, Expr)) else tuple(by)
        return self.pipeline().aggregate(
            by=[self._output_value(value) for value in keys],
            **{name: self._output_value(value) for name, value in metrics.items()},
        )

    def limit(self, count):
        return self.pipeline().limit(count)

    def offset(self, count):
        return self.pipeline().offset(count)

    def distinct(self):
        return self.pipeline().distinct()

    def order_by(self, *keys):
        return self.pipeline().order_by(*[self._output_value(value) for value in keys])

    def rename_columns(self, names):
        return self.pipeline().rename_columns(names)

    def drop_columns(self, *columns):
        return self.pipeline().drop_columns(*columns)

    def cast_columns(self, types):
        return self.pipeline().cast_columns(types)

    def trim_spaces(self, *columns):
        return self.pipeline().trim_spaces(*columns)

    def lowercase_text(self, *columns):
        return self.pipeline().lowercase_text(*columns)

    def uppercase_text(self, *columns):
        return self.pipeline().uppercase_text(*columns)

    def replace_empty_strings_with_null(self, *columns):
        return self.pipeline().replace_empty_strings_with_null(*columns)

    def replace_nulls(self, values):
        return self.pipeline().replace_nulls(values)

    def keep_first_row_per_key(self, *, by, order_by):
        return self.pipeline().keep_first_row_per_key(by=by, order_by=order_by)

    def keep_rows_matching(self, other, *, on):
        return self.pipeline().keep_rows_matching(other, on=on)

    def exclude_rows_matching(self, other, *, on):
        return self.pipeline().exclude_rows_matching(other, on=on)

    def fill_missing(self, values):
        return self.pipeline().fill_missing(values)

    def normalize_text(self, *columns, case="lower", blanks_as_null=True):
        return self.pipeline().normalize_text(*columns, case=case, blanks_as_null=blanks_as_null)

    def deduplicate(self, *, by, order_by):
        return self.pipeline().deduplicate(by=by, order_by=order_by)

    def keep_matching(self, other, *, on):
        return self.pipeline().keep_matching(other, on=on)

    def exclude_matching(self, other, *, on):
        return self.pipeline().exclude_matching(other, on=on)

    def join(self, other, *, on, how="inner", columns=None):
        def scoped(value):
            if hasattr(value, "to_expression"):
                value = value.to_expression()
            if isinstance(value, exp.Expression):
                value = value.copy()
                for column in value.find_all(exp.Column):
                    if column.table == self._relation.alias_or_name:
                        column.set("table", exp.to_identifier("left_input", quoted=True))
                    elif isinstance(other, Table) and column.table == other._relation.alias_or_name:
                        column.set("table", exp.to_identifier("right_input", quoted=True))
            return value

        if not callable(on):
            if (
                isinstance(other, Table)
                and self._relation.alias_or_name == other._relation.alias_or_name
            ):
                raise SelectJoinError("Alias self-join inputs or use an on= row callback.")
            on = scoped(on)
        if isinstance(columns, dict):
            columns = {name: scoped(value) for name, value in columns.items()}
        return self.pipeline().join(other, on=on, how=how, columns=columns)

    def join_lateral(self, other, *, alias, on=None, how="inner"):
        return self.pipeline().join_lateral(other, alias=alias, on=on, how=how)

    def union(self, other, *, distinct=True):
        return self.pipeline().union(other, distinct=distinct)

    def intersect(self, other, *, distinct=True):
        return self.pipeline().intersect(other, distinct=distinct)

    def except_(self, other, *, distinct=True):
        return self.pipeline().except_(other, distinct=distinct)

    def apply(self, component, *args, **kwargs):
        return self.pipeline().apply(component, *args, **kwargs)

    def named(self, name):
        return self.pipeline().named(name)

    def scalar(self):
        return self.pipeline().scalar()

    def exists(self):
        return self.pipeline().exists()

    def pivot(self, *, by, values, **metrics):
        return self.pipeline().pivot(
            by=self._output_value(by),
            values=values,
            **{name: self._output_value(value) for name, value in metrics.items()},
        )

    def unpivot(self, *columns, value="value", name="name", include_nulls=False):
        return self.pipeline().unpivot(
            *columns, value=value, name=name, include_nulls=include_nulls
        )

    @property
    def schema(self):
        """Declared or inferred fields, including for project references."""
        return self.pipeline().schema


class SQLQuery(Query):
    """One SQL query block: clauses do not represent pipeline execution order."""

    def from_(self, relation):
        dialect = self.dialect
        if isinstance(relation, Table):
            dialect = dialect or relation._dialect
            relation = relation.to_expression()
        elif isinstance(relation, exp.Expression):
            dialect = dialect or relation.meta.get("selectjoin_dialect")
        return SQLQuery(self._expression.from_(relation, dialect=dialect), dialect)

    def join(self, relation, *, on=None, using=None, how="inner", relationship=None):
        if relationship not in (None, "one_to_one", "one_to_many", "many_to_one", "many_to_many"):
            raise SelectJoinError("Unknown join relationship; use many_to_one, etc.")
        if on is None and using is None and how.lower() != "cross":
            raise SelectJoinError("join() requires on= or using=; use how='cross' explicitly.")
        result = super().join(relation, on=on, using=using, how=how)
        if relationship:
            result._expression.args["joins"][-1].meta["selectjoin_relationship"] = relationship
        return result

    def qualify(self, *conditions):
        return self._clause("qualify", *conditions)


def select(*columns, dialect=None, **named_columns):
    """Start SELECT outputs, then add .from_(), .where(), .group_by(), etc."""
    if not columns and not named_columns:
        raise SelectJoinError("select() requires at least one projection/output column.")
    context = _ACTIVE_CONTEXT.get()
    dialect = dialect or (context.dialect if context else None)
    return SQLQuery(exp.Select(), dialect).select(*columns, **named_columns)


def row_number():
    return Expr(exp.RowNumber())


def lag(value, *, offset=1, default=None):
    from .functions import lag as window_lag

    return window_lag(value, offset=offset, default=default)


def count(value=None, *, distinct=False):
    node = exp.Star() if value is None else expression(value)
    if distinct:
        if value is None:
            raise SelectJoinError("count(distinct=True) requires an expression.")
        node = exp.Distinct(expressions=[node])
    return Expr(exp.Count(this=node))
