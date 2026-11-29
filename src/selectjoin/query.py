"""A small, immutable authoring layer with familiar SQL clauses."""

from dataclasses import dataclass
from typing import Callable

from sqlglot import exp, select

from .api import SelectJoinError, literal, sql


@dataclass(frozen=True)
class Query:
    """A composable query. Every clause returns a new Query."""

    _expression: exp.Query
    dialect: str | None = None

    def __post_init__(self):
        if not isinstance(self._expression, exp.Query):
            raise SelectJoinError("Query requires a SQLGlot SELECT or set query.")

    @classmethod
    def from_(cls, relation: str | exp.Expression, *, dialect: str | None = None) -> "Query":
        """Start with SELECT * from a reference, table, or aliased subquery."""
        if dialect is None and isinstance(relation, exp.Expression):
            dialect = relation.meta.get("selectjoin_dialect")
        return cls(select("*").from_(relation, dialect=dialect), dialect)

    @classmethod
    def from_expression(cls, expression: exp.Query, *, dialect=None) -> "Query":
        """Use a native SQLGlot query as the starting point."""
        if isinstance(expression, Query):
            dialect = dialect or expression.dialect
            expression = expression.to_expression()
        return cls(expression.copy(), dialect)

    def to_expression(self) -> exp.Query:
        """Return an independent SQLGlot tree for advanced SQL construction."""
        return self._expression.copy()

    def pipeline(self):
        """Use ordered transformations on this query's result."""
        from .relation import Relation

        return Relation.from_expression(self, dialect=self.dialect)

    @property
    def schema(self):
        """Inferred output name -> SQL type; None means an unknown output shape."""
        from .contracts import output_schema

        return output_schema(self.to_expression(), self.dialect)

    def sql(self, *, dialect=None, pretty=True):
        """Render standalone SQL. Project references need Project.compile() instead."""
        from sqlglot.errors import ErrorLevel

        from .capabilities import validate_features
        from .function_registry import lower_functions
        from .rendering import cte_query

        if any(table.meta.get("selectjoin_ref") for table in self._expression.find_all(exp.Table)):
            raise SelectJoinError("Use Project.compile() to include source/model dependencies.")
        try:
            tree = lower_functions(self._expression, dialect or self.dialect)
            validate_features(tree, dialect or self.dialect)
            return (
                cte_query(tree)
                .sql(
                    dialect=dialect or self.dialect,
                    pretty=pretty,
                    unsupported_level=ErrorLevel.RAISE,
                )
                .rstrip(";")
                + ";\n"
            )
        except Exception as error:
            raise SelectJoinError(f"Cannot render query: {error}") from error

    def rename_columns(self, names):
        from .presets import rename_columns

        return rename_columns(self, names)

    def drop_columns(self, *columns):
        from .presets import drop_columns

        return drop_columns(self, *columns)

    def cast_columns(self, types):
        from .presets import cast_columns

        return cast_columns(self, types)

    def trim_spaces(self, *columns):
        from .presets import trim_spaces

        return trim_spaces(self, *columns)

    def lowercase_text(self, *columns):
        from .presets import lowercase_text

        return lowercase_text(self, *columns)

    def uppercase_text(self, *columns):
        from .presets import uppercase_text

        return uppercase_text(self, *columns)

    def replace_empty_strings_with_null(self, *columns):
        from .presets import replace_empty_strings_with_null

        return replace_empty_strings_with_null(self, *columns)

    def replace_nulls(self, values):
        from .presets import replace_nulls

        return replace_nulls(self, values)

    def keep_first_row_per_key(self, *, by, order_by):
        from .presets import keep_first_row_per_key

        return keep_first_row_per_key(self, by=by, order_by=order_by)

    def keep_rows_matching(self, other, *, on):
        from .presets import keep_rows_matching

        return keep_rows_matching(self, other, on=on)

    def exclude_rows_matching(self, other, *, on):
        from .presets import exclude_rows_matching

        return exclude_rows_matching(self, other, on=on)

    def fill_missing(self, values):
        from .presets import fill_missing

        return fill_missing(self, values)

    def normalize_text(self, *columns, case="lower", blanks_as_null=True):
        from .presets import normalize_text

        return normalize_text(self, *columns, case=case, blanks_as_null=blanks_as_null)

    def deduplicate(self, *, by, order_by):
        from .presets import deduplicate

        return deduplicate(self, by=by, order_by=order_by)

    def keep_matching(self, other, *, on):
        from .presets import keep_matching

        return keep_matching(self, other, on=on)

    def exclude_matching(self, other, *, on):
        from .presets import exclude_matching

        return exclude_matching(self, other, on=on)

    def _clause(self, name, *args, **kwargs) -> "Query":
        method = getattr(self._expression, name, None)
        if not callable(method):
            raise SelectJoinError(f"{name}() cannot be used on this query; wrap it with .as_().")

        def unwrap(value):
            return value.to_expression() if hasattr(value, "to_expression") else value

        return type(self)(
            method(
                *[unwrap(value) for value in args],
                dialect=self.dialect,
                **{key: unwrap(value) for key, value in kwargs.items()},
            ),
            self.dialect,
        )

    def select(self, *columns, **named_columns) -> "Query":
        """Set outputs, e.g. select('customer_id', revenue=fn.sum(fn.col('amount')))."""
        if not columns and not named_columns:
            raise SelectJoinError("select() requires at least one output column.")
        outputs = [
            value.to_expression() if hasattr(value, "to_expression") else value for value in columns
        ]
        for name, value in named_columns.items():
            if hasattr(value, "to_expression"):
                value = value.to_expression()
            if isinstance(value, str):
                value = sql(value, dialect=self.dialect)
            elif not isinstance(value, exp.Expression):
                value = literal(value)
            # Quoting makes even reserved words valid output names.
            outputs.append(value.unalias().as_(name, quoted=True))
        return self._clause("select", *outputs, append=False)

    def derive(self, **attributes) -> "Query":
        """Keep input columns and add attributes that later steps can reference."""
        if not attributes:
            raise SelectJoinError("derive() requires at least one named attribute.")
        expressions = {}
        for name, value in attributes.items():
            if hasattr(value, "to_expression"):
                value = value.to_expression()
            expression = sql(value, dialect=self.dialect) if isinstance(value, str) else value
            if not isinstance(expression, exp.Expression):
                expression = literal(expression)
            if any(col.table for col in expression.find_all(exp.Column)):
                raise SelectJoinError(
                    "derive() uses current output columns; use unqualified column names."
                )
            if any(
                col.name in attributes and not col.table for col in expression.find_all(exp.Column)
            ):
                raise SelectJoinError(
                    "derive() attributes use input columns; "
                    "derive dependent attributes in separate calls."
                )
            expressions[name] = expression
        known_columns = self._expression.named_selects
        if any(name in known_columns for name in expressions):
            raise SelectJoinError(
                "derive() adds new columns; use select() to replace output columns."
            )
        derived = Query.from_(self.as_("__sj_input"), dialect=self.dialect).select(
            "*", **expressions
        )
        # An outer query makes new aliases available to WHERE and later derive calls.
        return Query.from_(derived.as_("__sj_attributes"), dialect=self.dialect)

    def aggregate(self, *, by=(), **metrics) -> "Query":
        """Set grouping keys and named aggregates in one call."""
        if not metrics:
            raise SelectJoinError("aggregate() requires at least one named metric.")
        columns = (by,) if isinstance(by, str) else tuple(by)
        expressions = [
            value.to_expression()
            if hasattr(value, "to_expression")
            else (sql(value, dialect=self.dialect) if isinstance(value, str) else value)
            for value in (*columns, *metrics.values())
        ]
        if any(
            col.table
            for value in expressions
            if isinstance(value, exp.Expression)
            for col in value.find_all(exp.Column)
        ):
            raise SelectJoinError(
                "aggregate() uses current output columns; use unqualified column names."
            )
        base = Query.from_(self.as_("__sj_rows"), dialect=self.dialect)
        result = base.select(*columns, **metrics)
        return result.group_by(*columns) if columns else result

    def where(self, *conditions) -> "Query":
        return self._clause(
            "where",
            *[
                value.to_expression() if hasattr(value, "to_expression") else value
                for value in conditions
            ],
        )

    def join(self, relation, *, on=None, using=None, how="inner") -> "Query":
        if on is not None and using is not None:
            raise SelectJoinError("join() accepts either on= or using=, not both.")
        return self._clause("join", relation, on=on, using=using, join_type=how)

    def group_by(self, *columns) -> "Query":
        return self._clause("group_by", *columns)

    def having(self, *conditions) -> "Query":
        return self._clause("having", *conditions)

    def order_by(self, *columns) -> "Query":
        return self._clause("order_by", *columns)

    def limit(self, count: int) -> "Query":
        if type(count) is not int or count < 0:
            raise SelectJoinError("limit() requires a non-negative integer.")
        return self._clause("limit", count)

    def offset(self, count):
        if type(count) is not int or count < 0:
            raise SelectJoinError("offset() requires a non-negative integer.")
        return self._clause("offset", count)

    def named_window(self, name, *, partition_by=(), order_by=(), frame=None):
        from .functions import row_number

        if not isinstance(name, str) or not name:
            raise SelectJoinError("Named windows require a non-empty name.")
        tree = self.to_expression()
        if not isinstance(tree, exp.Select):
            raise SelectJoinError("named_window() requires a SELECT query.")
        windows = list(tree.args.get("windows") or [])
        if any(item.this.name == name for item in windows):
            raise SelectJoinError(f"Window {name!r} is already declared.")
        window = (
            row_number()
            .over(partition_by=partition_by, order_by=order_by, frame=frame)
            .to_expression()
        )
        window.set("this", exp.to_identifier(name, quoted=True))
        windows.append(window)
        tree.set("windows", windows)
        return type(self)(tree, self.dialect)

    def _single_output(self):
        names = self._expression.named_selects
        if "*" in names:
            names = list(self.schema or {})
        if len(names) != 1:
            raise SelectJoinError(
                "Scalar/IN subqueries must select exactly one known output column."
            )

    def scalar(self):
        from .relation import Expr

        self._single_output()
        return Expr(self.to_expression().subquery())

    def exists(self):
        from .relation import Expr

        return Expr(exp.Exists(this=self.to_expression()))

    def not_exists(self):
        return ~self.exists()

    def compile(self, *, parameters, dialect=None, pretty=True):
        from .query_operations import bind_parameters

        return bind_parameters(
            self.sql(dialect=dialect, pretty=pretty), parameters, dialect or self.dialect
        )

    def rollup(self, *columns):
        return self._grouping("rollup", [columns])

    def cube(self, *columns):
        return self._grouping("cube", [columns])

    def grouping_sets(self, *groups):
        return self._grouping("grouping_sets", groups)

    def _grouping(self, kind, groups):
        from .relation import expression

        trees = [
            [exp.to_column(v) if isinstance(v, str) else expression(v) for v in group]
            for group in groups
        ]
        node = self.to_expression()
        cls = {"rollup": exp.Rollup, "cube": exp.Cube, "grouping_sets": exp.GroupingSets}[kind]
        values = (
            [exp.Tuple(expressions=values) for values in trees]
            if kind == "grouping_sets"
            else trees[0]
        )
        node.set("group", exp.Group(**{kind: [cls(expressions=values)]}))
        return type(self)(node, self.dialect)

    def join_lateral(self, other, *, alias, on=None, how="inner"):
        from .sql_api import validate_alias

        validate_alias(alias)
        if not isinstance(other, Query):
            raise SelectJoinError("join_lateral() requires a query.")
        lateral = exp.Lateral(
            this=other.to_expression().subquery(),
            alias=exp.TableAlias(this=exp.to_identifier(alias)),
        )
        return self.join(lateral, on=on if on is not None else exp.true(), how=how)

    def pivot(self, *, by, values, **metrics):
        from .query_operations import pivot

        return pivot(self, by=by, values=values, metrics=metrics)

    def unpivot(self, *columns, value="value", name="name", include_nulls=False):
        from .query_operations import unpivot

        return unpivot(self, columns, value=value, name=name, include_nulls=include_nulls)

    def distinct(self) -> "Query":
        if not isinstance(self._expression, exp.Select):
            raise SelectJoinError("distinct() requires a SELECT query.")
        return type(self)(self._expression.distinct(), self.dialect)

    def with_(self, name: str, *, as_, recursive=False) -> "Query":
        expression = as_.to_expression() if isinstance(as_, Query) else as_
        return self._clause("with_", name, as_=expression, recursive=recursive)

    def as_(self, alias: str) -> exp.Subquery:
        """Use this query as an inline relation with an explicit alias."""
        relation = self._expression.subquery(alias)
        relation.meta["selectjoin_dialect"] = self.dialect
        return relation

    def cte(self, name: str):
        """Expose this step's columns; the compiler lifts it into a named CTE."""
        from .sql_api import Table, validate_alias

        validate_alias(name)
        relation = self.as_(name)
        relation.meta["selectjoin_named_stage"] = name
        return Table(relation, self.dialect)

    def named(self, name: str):
        """Name this result as a CTE boundary and continue ordered transformations."""
        return self.cte(name).pipeline()

    def _combine(self, operation, other, *, distinct) -> "Query":
        expression = other.to_expression() if isinstance(other, Query) else other
        return self._clause(operation, expression, distinct=distinct)

    def union(self, other, *, distinct=True) -> "Query":
        return self._combine("union", other, distinct=distinct)

    def intersect(self, other, *, distinct=True) -> "Query":
        return self._combine("intersect", other, distinct=distinct)

    def except_(self, other, *, distinct=True) -> "Query":
        return self._combine("except_", other, distinct=distinct)

    def apply(self, component: Callable, *args, **kwargs) -> "Query":
        """Apply an imported Python function: component(query, *args, **kwargs)."""
        result = component(self, *args, **kwargs)
        if not isinstance(result, Query):
            raise SelectJoinError("An applied component must return a Query.")
        return result
