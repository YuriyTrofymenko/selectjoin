import pytest
from sqlglot import exp

from selectjoin import Context, Project, Query, SelectJoinError, column, literal, select
from selectjoin import functions as fn
from selectjoin.api import reference_name
from selectjoin.starter import init_project


def test_named_outputs_and_query_branches_do_not_mutate_base():
    base = Query.from_("raw.orders", dialect="postgres")
    small = base.where(column("amount") < literal(100)).select("id", amount="amount").limit(5)
    large = base.where(column("amount") >= literal(100)).select(
        "id", **{"order": fn.sum(fn.col("amount"))}
    )
    assert base.to_expression().sql() == "SELECT * FROM raw.orders"
    assert "amount < 100" in small.to_expression().sql()
    assert "amount >= 100" in large.to_expression().sql()
    assert small.to_expression().args["limit"].expression.to_py() == 5
    assert small.to_expression().named_selects == ["id", "amount"]
    assert large.to_expression().named_selects == ["id", "order"]
    assert 'AS "order"' in large.to_expression().sql(dialect="postgres")
    # Replacing the projection does not accidentally retain SELECT * or old outputs.
    assert small.select("id").to_expression().named_selects == ["id"]


def test_components_apply_parameters_and_preserve_the_input_query():
    def minimum_amount(query, *, minimum):
        return query.where(column("orders.amount") >= literal(minimum))

    base = Query.from_("raw.orders AS orders")
    changed = base.apply(minimum_amount, minimum=100)
    condition = changed.to_expression().args["where"].this
    assert isinstance(condition, exp.GTE)
    assert condition.this.table == "orders"
    assert condition.this.name == "amount"
    assert base.to_expression().args.get("where") is None
    assert (
        minimum_amount(base, minimum=200).to_expression().args["where"].this.expression.to_py()
        == 200
    )
    with pytest.raises(SelectJoinError, match="must return a Query"):
        base.apply(lambda query: "SELECT 1")


def test_join_group_having_named_metrics_order_and_distinct():
    orders = exp.to_table("raw.orders").as_("orders")
    customers = exp.to_table("raw.customers").as_("customers")
    query = (
        Query.from_(orders)
        .join(customers, using=["customer_id"], how="left")
        .group_by("customers.customer_id")
        .having(fn.sum(fn.col("orders.amount")) > literal(0))
        .select("customers.customer_id", revenue=fn.sum(fn.col("orders.amount")), orders=fn.count())
        .order_by("revenue DESC")
        .distinct()
    ).to_expression()
    assert query.find(exp.Join).args["side"] == "LEFT"
    assert query.args["group"].expressions[0].table == "customers"
    assert query.find(exp.Having) is not None
    assert query.args["distinct"] is not None
    assert query.named_selects == ["customer_id", "revenue", "orders"]
    assert query.args["order"] is not None


@pytest.mark.parametrize("operation", ["union", "intersect", "except_"])
def test_set_queries_and_inline_subqueries(operation):
    first = Query.from_("raw.a").select("id")
    second = Query.from_("raw.b").select("id")
    combined = getattr(first, operation)(second, distinct=False)
    assert isinstance(combined.to_expression(), exp.SetOperation)
    wrapped = Query.from_(combined.as_("combined")).where("id > 0").select("id")
    assert wrapped.to_expression().find(exp.Subquery).alias == "combined"
    assert first.to_expression().sql() == "SELECT id FROM raw.a"


def test_ctes_native_escape_hatch_and_dependency_metadata():
    ctx = Context("model", "model", "duckdb")
    upstream = Query.from_(ctx.ref("orders")).select("id")
    query = Query.from_("local").with_("local", as_=upstream).select("id")
    assert query.to_expression().find(exp.Table).name == "local"
    tables = list(query.to_expression().find_all(exp.Table))
    assert any(table.meta.get("selectjoin_ref") == "orders" for table in tables)
    tree = query.to_expression()
    tree.set("limit", exp.Limit(expression=literal(1)))
    assert query.to_expression().args.get("limit") is None
    assert Query.from_expression(tree).to_expression().args["limit"].expression.to_py() == 1
    assert Query.from_expression(select("1")).to_expression().sql() == "SELECT 1"


def test_dialect_specific_named_expressions_are_parsed_using_query_dialect():
    ctx = Context("orders", "source", "bigquery")
    base = Query.from_(ctx.table("raw.orders"))
    query = base.select(
        **{"order": "`orders`.`amount`", "description": literal("O'Reilly")}
    ).to_expression()
    amount = query.expressions[0].this
    assert isinstance(amount, exp.Column)
    assert amount.table == "orders"
    assert amount.name == "amount"
    assert "AS `order`" in query.sql(dialect="bigquery")
    assert query.expressions[1].this.to_py() == "O'Reilly"
    assert base.dialect == Query.from_(base.as_("orders")).dialect == "bigquery"
    assert Query.from_(ctx.table("raw.orders"), dialect="postgres").dialect == "postgres"


def test_column_qualifiers_and_aggregate_helpers():
    assert column("orders.amount").sql() == "orders.amount"
    assert column("amount", table="orders").sql() == "orders.amount"
    assert column('orders."total.amount"').name == "total.amount"
    assert fn.count().sql() == "COUNT(*)"
    assert fn.count(fn.col("orders.id"), distinct=True).sql() == "COUNT(DISTINCT orders.id)"
    assert fn.avg(fn.col("amount")).sql() == "AVG(amount)"
    assert fn.min(fn.col("amount")).sql() == "MIN(amount)"
    assert fn.max(fn.col("amount")).sql() == "MAX(amount)"


def test_starter_components_return_correct_qualified_columns(tmp_path):
    project = Project.load(init_project(tmp_path / "shop", template="shop"))
    revenue = project.units["customer_revenue"].query
    predicate = revenue.find(exp.Case).args["ifs"][0].this
    # The component receives the upstream model and qualifies columns with it.
    assert predicate.this.table == reference_name("completed_orders")
    assert predicate.this.name == "amount"
    assert predicate.expression.to_py() == 100
    assert project.units["customer_revenue"].dependencies == {"customers", "completed_orders"}
    assert project.units["completed_orders"].dependencies == {"orders"}


@pytest.mark.parametrize("count", [-1, True, "5", 1.5])
def test_limit_rejects_invalid_values(count):
    with pytest.raises(SelectJoinError, match="non-negative integer"):
        Query.from_("raw.orders").limit(count)


def test_empty_outputs_and_ambiguous_join_conditions_fail():
    query = Query.from_("raw.orders")
    with pytest.raises(SelectJoinError, match="at least one output"):
        query.select()
    with pytest.raises(SelectJoinError, match="either on= or using="):
        query.join("raw.customers", on="1=1", using=["id"])
