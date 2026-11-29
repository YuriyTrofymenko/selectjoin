import importlib.util
import json
from datetime import timedelta

import pytest
from sqlglot import exp, parse_one

from selectjoin import Context, Project, Relation, SelectJoinError, freshness, sql
from selectjoin.cli import main
from selectjoin.development import editor_types, fingerprint, watch
from selectjoin.starter import init_project


def test_pipeline_preserves_limit_then_filter_and_added_aliases():
    orders = Context("test", "model", "duckdb").query("orders")
    filtered = orders.limit(10).where(lambda row: row.c.amount > 100)
    tree = filtered.to_expression()
    assert tree.args.get("limit") is None
    assert tree.args["where"].find(exp.GT) is not None
    assert tree.args["from_"].this.this.args["limit"].expression.to_py() == 10
    added = orders.derive(net=orders.c.amount - 5).where(lambda row: row.c.net > 0)
    assert added.to_expression().args["where"].find(exp.Column).name == "net"
    assert orders.to_expression().args.get("where") is None


def test_python_expressions_quote_values_and_reject_truthiness():
    row = Context("test", "model", "duckdb").query("orders")
    condition = (row.c.status == "O'Reilly") & (row.c.amount >= 0)
    parsed = parse_one(row.where(condition).to_expression().sql())
    assert any(value.this == "O'Reilly" for value in parsed.find_all(exp.Literal))
    assert isinstance((row.c.status == None).tree, exp.Is)  # noqa: E711
    assert isinstance((row.c.status != None).tree, exp.Not)  # noqa: E711
    assert (100 - row.c.amount).tree.this.to_py() == 100
    with pytest.raises(SelectJoinError, match="truth value"):
        bool(condition)
    with pytest.raises(SelectJoinError, match="sql"):
        row.where("amount > 1")
    assert row.where(sql("amount > 1"))


def test_pipeline_joins_and_aggregates_have_explicit_outputs(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    file = root / "models" / "joined.py"
    file.write_text("""from selectjoin import model
@model(grain="customer_id")
def build(ctx):
    orders, customers = ctx.query("stg_orders"), ctx.query("stg_customers")
    joined = orders.join(customers,
        on=lambda left, right: left.customer_id == right.customer_id,
        columns=lambda left, right: {"customer_id": left.customer_id, "amount": left.gross_amount})
    return joined.aggregate(by="customer_id", revenue=lambda row: row.c.amount.sum()).where(
        lambda row: row.c.revenue > 0)
""")
    project = Project.load(root)
    assert project.inspect("joined")["columns"] == {
        "customer_id": "BIGINT",
        "revenue": "DECIMAL(18, 2)",
    }
    assert set(project.unit("joined").dependencies) == {"stg_orders", "stg_customers"}


def test_column_typos_report_location_and_suggestion(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    file = root / "models" / "typo.py"
    file.write_text("""from selectjoin import model
@model
def build(ctx):
    orders = ctx.query("stg_orders")
    return orders.derive(net=orders.c.gross_amunt - orders.c.discount_amount)
""")
    with pytest.raises(SelectJoinError, match="typo.py:5.*Did you mean 'gross_amount'"):
        Project.load(root)


@pytest.mark.parametrize(
    "query, grain, message",
    [
        ('ctx.query("stg_orders").select("missing")', (), "could not be resolved"),
        ('ctx.query("stg_orders").select("order_id")', ("missing",), "Grain columns"),
        (
            'ctx.query("stg_orders").select("order_id").union('
            'ctx.query("stg_customers").select("customer_id", "customer_name"))',
            (),
            "column counts",
        ),
        (
            'ctx.query("stg_orders").select("order_id").union(ctx.query("stg_customers").select("customer_name"))',
            (),
            "incompatible",
        ),
    ],
)
def test_offline_contract_errors(tmp_path, query, grain, message):
    root = init_project(tmp_path / "project", template="layers")
    (root / "models" / "bad.py").write_text(
        f"from selectjoin import model\n@model(grain={grain!r})\n"
        f"def build(ctx):\n    return {query}\n"
    )
    with pytest.raises(SelectJoinError, match=message):
        Project.load(root)


def test_missing_raw_column_is_checked_against_declared_schema(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    file = root / "sources" / "orders.py"
    file.write_text(file.read_text().replace("raw.order_id,", "raw.typo_id,"))
    with pytest.raises(SelectJoinError, match="sources/orders.py.*typo_id"):
        Project.load(root)


def test_freshness_column_is_validated_without_execution(tmp_path):
    project = Project.load(init_project(tmp_path / "project", template="layers"))
    rule = freshness("stg_orders", column="missing_time", max_age=timedelta(hours=1))
    with pytest.raises(SelectJoinError, match="Invalid check query"):
        project.compile_check(rule)


@pytest.mark.parametrize(
    "materialization,kind", [("table", "TABLE"), ("view", "VIEW"), ("ephemeral", None)]
)
def test_materializations_are_only_generated_sql(tmp_path, materialization, kind):
    root = init_project(tmp_path / "project", template="layers")
    (root / "models" / "output.py").write_text(
        "from selectjoin import model\n"
        f'@model(materialization={materialization!r}, relation="analytics.orders")\n'
        'def build(ctx):\n    return ctx.query("stg_orders").select("order_id")\n'
    )
    project = Project.load(root)
    tree = parse_one(project.materialize("output", dialect="postgres"), dialect="postgres")
    if kind:
        assert isinstance(tree, exp.Create)
        assert tree.args["kind"] == kind
        assert tree.this.sql() == "analytics.orders"
        assert tree.expression.find(exp.Table) is not None
    else:
        assert isinstance(tree, exp.Select)
    assert not project.compile("output").startswith("CREATE")
    with pytest.raises(SelectJoinError, match="Sources"):
        project.materialize("orders")


def test_lineage_traces_values_through_models_without_sibling_columns(tmp_path):
    project = Project.load(init_project(tmp_path / "project", template="layers"))
    graph = project.lineage("mart_customer_revenue", "net_revenue")
    assert {"from": "stg_orders", "to": "int_all_orders"} in graph["ref_edges"]
    edges = graph["column_edges"]
    assert any(
        edge["from_model"] == "stg_orders" and edge["from_column"] == "gross_amount"
        for edge in edges
    )
    assert any(
        edge["from_model"] == "raw.orders" and edge["from_column"] == "amount" for edge in edges
    )
    assert not any(edge["from_column"] == "customer_id" for edge in edges)
    assert not any(edge["to_column"] == "loyalty_adjusted_amount" for edge in edges)
    with pytest.raises(SelectJoinError, match="Unknown output column"):
        project.lineage("stg_orders", "missing")


def test_generated_editor_types_are_importable_and_typed(tmp_path):
    project = Project.load(init_project(tmp_path / "project", template="layers"))
    path = tmp_path / "typed_models.py"
    path.write_text(editor_types(project))
    spec = importlib.util.spec_from_file_location("typed_models", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    orders = module.stg_orders(Context("test", "model", "duckdb"))
    assert "gross_amount" in type(orders.c).__annotations__
    assert orders.c.gross_amount.tree.name == "gross_amount"
    assert isinstance(orders.limit(2), Relation)


def test_watch_fingerprints_components_and_keeps_last_valid_sql(tmp_path, capsys):
    root = init_project(tmp_path / "project", template="layers")
    output = root / "target" / "watch.sql"
    watch(root, "int_order_attributes", once=True, output=output)
    before = output.read_text()
    assert '"stg_orders" AS' in before
    stamp = fingerprint(root)
    helper = root / "components" / "orders.py"
    helper.write_text(helper.read_text() + "\n# local change\n")
    assert fingerprint(root) != stamp
    with pytest.raises(SelectJoinError, match="already exists"):
        watch(root, "int_order_attributes", once=True, output=output)
    helper.write_text("this is not valid python !")
    with pytest.raises(SelectJoinError):
        watch(root, "int_order_attributes", once=True, output=output, force=True)
    assert output.read_text() == before
    assert "Compiled" in capsys.readouterr().out


def test_inspection_cli_modes(tmp_path, capsys):
    root = init_project(tmp_path / "project", template="layers")
    args = ["--project", str(root)]
    assert main(["inspect", "stg_orders", "--json", *args]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["columns"]["gross_amount"] == "DECIMAL(18, 2)"
    assert info["validated_inputs"] is True
    assert main(["compile", "stg_orders", "--local", *args]) == 0
    assert 'FROM "orders"' in capsys.readouterr().out
    assert main(["compile", "stg_orders", "--readable", *args]) == 0
    assert 'WITH "orders" AS' in capsys.readouterr().out
    assert main(["lineage", "stg_orders", "--column", "gross_amount", *args]) == 0
    assert json.loads(capsys.readouterr().out)["column_edges"]
    assert main(["types", "--output", str(root / "components" / "typed_models.py"), *args]) == 0
    assert main(["types", "--output", str(root / "components" / "typed_models.py"), *args]) == 1
