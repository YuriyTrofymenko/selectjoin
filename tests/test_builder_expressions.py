"""Behavioral expression checks use only SELECT queries over inline fixtures."""

import runpy
import sqlite3
from pathlib import Path

import pytest
from sqlglot import exp, parse_one

from selectjoin import (
    Expr,
    FunctionRegistry,
    Project,
    SelectJoinError,
    case,
    groups_between,
    if_else,
    range_between,
    recursive_cte,
    ref,
    relation,
    rows_between,
    select,
    unnest,
)
from selectjoin import functions as fn
from selectjoin.rendering import cte_query


def execute(query, parameters=None):
    tree = query.to_expression()
    values = [
        (1, " Complete ", 10),
        (2, "", 20),
        (3, None, None),
        (4, "cancelled", 0),
    ]
    fixture = None
    for row in values:
        value = exp.select(
            *[exp.convert(value).as_(name) for name, value in zip(("id", "status", "amount"), row)]
        )
        fixture = value if fixture is None else fixture.union(value, distinct=False)
    tree = tree.with_("orders", as_=fixture)
    rendered = cte_query(tree).sql(dialect="sqlite")
    with sqlite3.connect(":memory:") as connection:
        cursor = connection.execute(rendered, parameters or {})
        return [c[0] for c in cursor.description], cursor.fetchall()


def orders():
    return relation("orders", schema={"id": "INT", "status": "TEXT", "amount": "INT"})


def test_helpers_share_expression_type_and_strings_are_values():
    assert isinstance(fn.sum(fn.col("amount")), Expr)
    assert fn.lower("completed").sql() == "LOWER('completed')"
    assert fn.lower(fn.col("status")).sql() == "LOWER(status)"
    assert fn.lower(fn.raw("UPPER(status)")).sql() == "LOWER(UPPER(status))"
    for value in ("O'Reilly", "x'); DROP TABLE users; --", None, True, 1.25):
        tree = parse_one(select(value=fn.lit(value)).sql(dialect="sqlite"))
        assert not tree.find(exp.Drop)
    assert fn.sum(fn.col("amount")).cast("DOUBLE").safe_divide(2).sql()


def test_case_nulls_predicates_strings_and_numeric_operations():
    base = orders()
    result = base.select(
        "id",
        label=case()
        .when(base.c.amount >= 20, "large")
        .when(base.c.amount > 0, "small")
        .otherwise("other"),
        status=fn.coalesce(fn.upper(fn.trim(base.c.status)), "unknown"),
        amount=fn.nullif(base.c.amount, 0),
        rounded=fn.round(base.c.amount.safe_divide(3), 2),
        negative=-base.c.id,
        remainder=base.c.id % 2,
        in_range=base.c.id.between(2, 3),
        null_equal=base.c.amount.null_safe_eq(None),
    )
    names, rows = execute(result)
    assert names == [
        "id",
        "label",
        "status",
        "amount",
        "rounded",
        "negative",
        "remainder",
        "in_range",
        "null_equal",
    ]
    assert rows == [
        (1, "small", "COMPLETE", 10, 3.33, -1, 1, 0, 0),
        (2, "large", "", 20, 6.67, -2, 0, 1, 0),
        (3, "other", "unknown", None, None, -3, 1, 1, 1),
        (4, "other", "CANCELLED", None, 0.0, -4, 0, 0, 0),
    ]
    query = base.where(base.c.status.ilike("%complete%")).select("id")
    assert execute(query)[1] == [(1,)]
    assert execute(base.where(base.c.id.isin([])))[1] == []
    assert execute(base.where(base.c.id.notin([1, 2])))[1] == [(3, None, None), (4, "cancelled", 0)]
    assert execute(
        base.select(found=base.c.status.contains("cancel"), suffix=base.c.status.substring(2, 3))
    )[1][-1] == (1, "anc")
    assert isinstance(if_else(base.c.id > 2, "yes", "no"), Expr)
    with pytest.raises(SelectJoinError, match="when"):
        case().sql()


def test_filtered_aggregates_and_empty_count():
    base = orders()
    result = base.aggregate(
        revenue=fn.sum(base.c.amount, where=base.c.id <= 2),
        count=fn.count(where=base.c.amount.is_not_null()),
        high=fn.count_if(base.c.amount >= 20),
        distinct=fn.count(base.c.amount, distinct=True),
        statuses=fn.string_agg(base.c.status, "|"),
    )
    assert execute(result)[1] == [(30, 3, 1, 3, " Complete ||cancelled")]
    assert execute(base.where(False).aggregate(count=fn.count_if(base.c.id > 0)))[1] == [(0,)]


def test_window_frames_lag_and_filtered_running_totals():
    base = orders()
    result = base.select(
        "id",
        moving=fn.sum(base.c.amount).over(order_by=[base.c.id], frame=rows_between(-1, 0)),
        running=fn.sum(base.c.amount, where=base.c.amount > 0).over(
            order_by=[base.c.id], frame=rows_between()
        ),
        previous=fn.lag(base.c.amount, default=-1).over(order_by=[base.c.id]),
        next=fn.lead(base.c.amount, default=-1).over(order_by=[base.c.id]),
        rank=fn.dense_rank().over(order_by=[base.c.id]),
        last=fn.last_value(base.c.id).over(order_by=[base.c.id], frame=rows_between(None, None)),
    )
    assert execute(result)[1] == [
        (1, 10, 10, -1, 20, 1, 4),
        (2, 30, 30, 10, None, 2, 4),
        (3, 20, 30, 20, 0, 3, 4),
        (4, 0, 30, None, -1, 4, 4),
    ]
    assert (
        "RANGE"
        in fn.sum(base.c.amount).over(order_by=[base.c.id], frame=range_between(-2, 0)).sql()
    )
    assert (
        "GROUPS"
        in fn.sum(base.c.amount).over(order_by=[base.c.id], frame=groups_between(-1, 0)).sql()
    )
    with pytest.raises(SelectJoinError, match="frame"):
        fn.sum(1).over(frame="wrong")
    with pytest.raises(SelectJoinError, match="start"):
        rows_between(2, 1)
    with pytest.raises(SelectJoinError, match="functions"):
        fn.col("id").over()


def test_scalar_exists_in_and_ordered_offset():
    base = orders()
    subquery = base.where(base.c.id <= 2).select("id")
    assert execute(base.where(base.c.id.isin(subquery)).select("id"))[1] == [(1,), (2,)]
    result = base.select(
        "id", total=base.aggregate(total=fn.sum(base.c.amount)).scalar(), found=subquery.exists()
    )
    assert execute(result)[1] == [(1, 30, 1), (2, 30, 1), (3, 30, 1), (4, 30, 1)]
    assert execute(base.order_by("id").offset(1).limit(2))[1] == [(2, "", 20), (3, None, None)]
    with pytest.raises(SelectJoinError, match="one"):
        base.scalar()


def test_parameters_are_bindings_not_interpolated_values():
    query = orders().where(lambda row: row.c.status == fn.param("status")).select("id")
    value = "x'); DROP TABLE users; --"
    compiled = query.compile(parameters={"status": value}, dialect="sqlite")
    assert value not in compiled.sql
    assert dict(compiled.parameters) == {"status": value}
    assert execute(query, compiled.parameters)[1] == []
    for supplied in ({}, {"status": "x", "extra": 2}):
        with pytest.raises(SelectJoinError, match="mismatch"):
            query.compile(parameters=supplied, dialect="sqlite")
    assert "$status" in query.compile(parameters={"status": None}, dialect="duckdb").sql
    assert "%(status)s" in query.compile(parameters={"status": None}, dialect="postgres").sql


def test_date_regex_json_and_structured_sql_is_dialect_aware():
    for dialect in ("duckdb", "postgres"):
        expressions = [
            fn.date_trunc("month", fn.col("occurred_at")),
            fn.extract("year", fn.col("occurred_at")),
            fn.date_add(fn.col("day"), 2),
            fn.date_diff(fn.col("a"), fn.col("b")),
            fn.parse_date("2026-10-01"),
            fn.parse_timestamp("2026-10-01 12:00:00"),
            fn.at_timezone(fn.col("occurred_at"), "UTC"),
            fn.regex_replace("aab", "a", "x"),
            fn.percentile(fn.col("amount"), 0.5),
            fn.stddev(fn.col("amount")),
            fn.array_agg(fn.col("amount")),
            fn.json_get(fn.col("payload"), "$.customer.name", scalar=True),
            fn.array_get(fn.array(10, 20), 0),
        ]
        for expression in expressions:
            rendered = expression.sql(dialect=dialect)
            assert parse_one(rendered, read=dialect)
        assert "[1]" in fn.array_get(fn.array(10, 20), 0).sql(dialect=dialect)
    assert execute(select(value=fn.json_get('{"a":"hello"}', "$.a", scalar=True)))[1] == [
        ("hello",)
    ]
    assert fn.struct(a=1, b="x").field("a").sql(dialect="duckdb")
    assert "UNNEST" in select("value").from_(unnest(fn.array(1, 2))).sql(dialect="postgres")
    with pytest.raises(SelectJoinError, match="unit"):
        fn.date_trunc("not a unit", fn.col("d"))


def test_registry_dispatch_types_and_scopes():
    registry = FunctionRegistry().register(
        "adjust",
        arity=1,
        returns="BIGINT",
        dialects={
            "duckdb": lambda value: value + 1,
            "postgres": lambda value: value + 2,
        },
    )
    project = Project()
    project.add_source("input", "orders", schema={"id": "INT", "amount": "INT"})
    project.add_model(
        "enriched", lambda: ref("input").derive(adjusted=registry.adjust(ref("input").amount))
    )
    assert project.columns("enriched")["adjusted"] == "BIGINT"
    assert "+ 1" in project.compile("enriched")
    assert "+ 2" in project.compile("enriched", dialect="postgres")
    assert registry.functions()[0].name == "adjust"
    second = FunctionRegistry().register("adjust", lambda v: v + 3, arity=1)
    first = FunctionRegistry().register("adjust", lambda v: second.adjust(v), arity=1)
    assert "+ 3" in first.adjust(1).sql(dialect="duckdb")
    total = FunctionRegistry().register(
        "total", lambda v: fn.sum(v), arity=1, returns="BIGINT", aggregate=True
    )
    value = (
        total.total(fn.col("amount"))
        .filter_where(fn.col("amount") > 0)
        .over(order_by=[fn.col("id")])
    )
    assert "FILTER" in value.sql(dialect="postgres")
    assert "OVER" in value.sql(dialect="postgres")
    with pytest.raises(SelectJoinError, match="implementation"):
        registry.adjust(1).sql(dialect="sqlite")
    with pytest.raises(SelectJoinError, match="arguments"):
        registry.adjust()
    recursive = FunctionRegistry()
    recursive.register("loop", lambda v: recursive.loop(v), arity=1)
    with pytest.raises(SelectJoinError, match="Recursive"):
        recursive.loop(1).sql()
    bad = FunctionRegistry().register("bad", lambda v: fn.col("unrelated"), arity=1)
    with pytest.raises(SelectJoinError, match="outside"):
        bad.bad(fn.col("amount")).sql()


def test_recursive_grouping_pivot_and_lateral_builders():
    numbers = recursive_cte(
        "numbers", select(n=1), lambda t: select(n=t.n + 1).from_(t).where(t.n < 3)
    )
    assert execute(numbers)[1] == [(1,), (2,), (3,)]
    query = select(fn.col("status"), fn.sum(fn.col("amount")).as_("total")).from_("orders")
    for grouped in (
        query.rollup("status"),
        query.cube("status"),
        query.grouping_sets(("status",), ()),
    ):
        for dialect in ("duckdb", "postgres"):
            assert parse_one(grouped.sql(dialect=dialect), read=dialect)
    pivot = (
        select("status", "amount")
        .from_("orders")
        .pivot(by="status", values=["complete", "cancelled"], total=fn.sum(fn.col("amount")))
    )
    assert "PIVOT" in pivot.sql(dialect="duckdb")
    assert "UNPIVOT" in select("a", "b").from_("orders").unpivot("a", "b").sql(dialect="duckdb")
    lateral = query.join_lateral(select(value=1), alias="extra", how="left")
    assert "LATERAL" in lateral.sql(dialect="postgres")


def test_named_windows_and_explicit_dialect_limits():
    base = orders()
    query = base.select("id", total=fn.sum(base.c.amount).over(window="running")).named_window(
        "running", order_by="id", frame=rows_between()
    )
    assert execute(query)[1] == [(1, 10), (2, 30), (3, 30), (4, 30)]
    for dialect in ("postgres", "duckdb"):
        assert 'WINDOW "running" AS' in query.sql(dialect=dialect)
    with pytest.raises(SelectJoinError, match="already"):
        query.named_window("running")
    with pytest.raises(SelectJoinError, match="Undeclared"):
        base.select(value=fn.sum(base.c.amount).over(window="missing")).sql(dialect="postgres")
    with pytest.raises(SelectJoinError, match="Undeclared"):
        base.select(value=fn.sum(base.c.amount).over(window="missing")).sql()
    with pytest.raises(SelectJoinError, match="require over"):
        select(value=fn.rank()).from_("orders").sql()
    with pytest.raises(SelectJoinError, match="not both"):
        fn.sum(1).over(window="running", order_by="id")
    for value, message in (
        (fn.try_cast("not an integer", "INT"), "TRY_CAST"),
        (fn.struct(id=1), "struct"),
        (fn.count(fn.col("id"), distinct=True).over(), "DISTINCT"),
        (fn.percentile(fn.col("amount"), 0.5).over(), "Ordered-set"),
    ):
        with pytest.raises(SelectJoinError, match=message):
            value.sql(dialect="postgres")
    for query, message in (
        (select("a").from_("orders").pivot(by="a", values=[1], n=fn.count()), "PIVOT"),
        (select("id").from_("orders").join_lateral(select(value=1), alias="x"), "LATERAL"),
    ):
        with pytest.raises(SelectJoinError, match=message):
            query.sql(dialect="sqlite")


def test_temporal_regex_and_string_lowering_uses_real_postgres_functions():
    for value in (
        fn.date_add(fn.col("d"), fn.col("offset")),
        fn.timestamp_add(fn.col("t"), fn.col("offset"), unit="quarter"),
        fn.timestamp_diff(fn.col("start"), fn.col("end"), unit="microsecond"),
        fn.date_diff(fn.col("start"), fn.col("end"), unit="month"),
        fn.log(fn.col("amount")),
    ):
        rendered = value.sql(dialect="postgres")
        assert "TIMESTAMP_ADD" not in rendered and "TIMESTAMPDIFF" not in rendered
        assert parse_one(rendered, read="postgres")
    assert "STRING_TO_ARRAY" in fn.split("a,b", ",").sql(dialect="postgres")
    assert "REGEXP_SUBSTR" in fn.regex_extract("abc", "(b)", 1).sql(dialect="postgres")
    assert "REGEXP_EXTRACT" in fn.regex_extract("abc", "(b)", 1).sql(dialect="duckdb")
    nested_json = fn.json_get(fn.col("payload"), "$.customer.orders[0].id", scalar=True).sql(
        dialect="postgres"
    )
    assert "JSON_EXTRACT_PATH_TEXT(CAST(payload AS JSON)" in nested_json
    assert "'customer', 'orders', '0', 'id'" in nested_json
    assert "DECIMAL" in fn.round(fn.col("amount"), 2).sql(dialect="postgres")
    assert execute(select(value=fn.concat("x", 1)))[1] == [("x1",)]
    assert execute(select(value=fn.concat("x", None)))[1] == [(None,)]
    assert fn.string_agg(fn.col("status"), order_by="id").sql(dialect="postgres")
    assert fn.legacy.sum("amount").sql() == fn.sum(fn.col("amount")).sql()
    assert fn.legacy.count("*").sql() == "COUNT(*)"
    assert (
        fn.legacy.sum_if("amount", "id > 0").sql()
        == fn.sum_if(fn.col("amount"), fn.col("id") > 0).sql()
    )
    for action in (
        lambda: fn.array_get(fn.array(1), -1),
        lambda: fn.array_get(fn.array(1), True),
        lambda: fn.sum(1, where="id > 0"),
        lambda: case().when("id > 0", 1),
        lambda: fn.log(1, base=1),
        lambda: fn.date_add(fn.col("d"), 1, unit="second"),
        lambda: fn.date_trunc("epoch", fn.col("d")),
        lambda: recursive_cte("bad", select(n=1), lambda t: select(n=t.n, other=1)),
    ):
        with pytest.raises(SelectJoinError):
            action()


def test_richer_workflow_preserves_types_dependencies_names_and_parameters():
    from selectjoin import MetadataSnapshot

    root = Path(__file__).resolve().parents[1]
    script = runpy.run_path(str(root / "examples/builder/workflow.py"))
    project = script["build_models"](MetadataSnapshot.load(root / "examples/starter/metadata.json"))
    assert len(project.models()) == 4
    assert project.columns("order_features")["status_label"] == "TEXT"
    assert project.columns("monthly_revenue")["orders"] == "BIGINT"
    assert "customer_running_amount" in project.columns("order_features")
    for dialect in ("duckdb", "postgres"):
        compiled = project.compile_parameters(
            "revenue_report", {"minimum_revenue": 100}, dialect=dialect
        )
        assert "calculated_order_features" in compiled.sql and "cleaned_orders" in compiled.sql
        assert "OVER" in compiled.sql and "FILTER" in compiled.sql
        assert parse_one(compiled.sql, read=dialect)
        assert compiled.parameters == {"minimum_revenue": 100}
    # Keep secrets out of repr and never interpolate runtime values.
    secret = "private-binding-value"
    compiled = (
        orders()
        .where(fn.col("status") == fn.param("status"))
        .compile(parameters={"status": secret}, dialect="sqlite")
    )
    assert secret not in repr(compiled) and secret not in compiled.sql


def test_pivot_unpivot_and_recursive_outputs_compose_with_models():
    project = Project()
    project.add_source("orders", "raw.orders", schema={"status": "TEXT", "amount": "DOUBLE"})
    project.add_model(
        "pivoted",
        lambda run: run.query("orders").pivot(
            by="status", values=["complete", "cancelled"], revenue=fn.sum(fn.col("amount"))
        ),
    )
    project.add_model(
        "long",
        lambda run: run.query("pivoted").unpivot(
            "complete_revenue", "cancelled_revenue", value="amount", name="status"
        ),
    )
    project.add_model(
        "numbers",
        lambda: recursive_cte(
            "numbers", select(n=1), lambda t: select(n=t.n + 1).from_(t).where(t.n < 4)
        ),
    )
    assert project.columns("pivoted") == {
        "complete_revenue": "DOUBLE",
        "cancelled_revenue": "DOUBLE",
    }
    assert project.columns("long") == {"status": "TEXT", "amount": "DOUBLE"}
    assert project.columns("numbers") == {"n": "INT"}
    assert "PIVOT" in project.compile("long") and "UNPIVOT" in project.compile("long")
    assert "WITH RECURSIVE" in project.compile("numbers")
    for value, message in (
        (fn.sum(fn.col("amount"), where=fn.col("amount") > 0), "ignores FILTER"),
        (fn.sum(fn.col("amount")) + 1, "direct aggregates"),
    ):
        with pytest.raises(SelectJoinError, match=message):
            orders().pivot(by="status", values=["complete"], n=value).sql(dialect="duckdb")
    with pytest.raises(SelectJoinError, match="literal"):
        orders().pivot(by="status", values=[fn.col("other")], n=fn.count())


def test_python_grouping_survives_into_sql():
    from selectjoin import column

    a, b, c = column("a"), column("b"), column("c")
    cases = {
        a * (1 - b): "a * (1 - b)",
        (a - b) * c: "(a - b) * c",
        a - (b - c): "a - (b - c)",
        a / (b * c): "a / (b * c)",
        1 - (a + b): "1 - (a + b)",
        -(a - b): "-(a - b)",
        # Grouping that SQL would apply anyway is not written out.
        a - b - c: "a - b - c",
    }
    for expression, expected in cases.items():
        assert expression.sql(dialect="duckdb") == expected
    assert (~((a > 1) & (b > 2))).sql(dialect="duckdb") == "NOT ((a > 1) AND (b > 2))"
