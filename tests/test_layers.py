import json

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import Scope, traverse_scope

from selectjoin import Project, Query, SelectJoinError, column, literal
from selectjoin import functions as fn
from selectjoin.cli import main
from selectjoin.components import latest_per_key
from selectjoin.starter import init_project


def test_layer_starter_exposes_use_cases_and_grains(tmp_path):
    project = Project.load(init_project(tmp_path / "project", template="layers"))
    assert len(project.units) == 11
    assert project.in_layer("staging") == ["stg_archived_orders", "stg_orders", "stg_customers"]
    assert set(project.in_layer("combine")) == {"int_all_orders", "int_orders_customers"}
    assert project.in_layer("marts") == ["mart_customer_revenue"]
    assert project.units["stg_orders"].grain == ("order_id",)
    assert project.units["mart_customer_revenue"].grain == ("customer_id",)
    assert project.units["int_order_customer_features"].layer == "features"
    assert project.units["int_order_attributes"].dependencies == {"int_all_orders"}
    assert set(project.related("stg_orders", "downstream")) == {
        "int_all_orders",
        "int_order_attributes",
        "int_orders_customers",
        "int_order_customer_features",
        "mart_customer_revenue",
    }


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_layered_mart_compiles_all_refs_and_dedup_queries(tmp_path, dialect):
    project = Project.load(init_project(tmp_path / "project", template="layers"))
    query = parse_one(project.compile("mart_customer_revenue", dialect=dialect), dialect=dialect)
    physical = {
        value.sql()
        for scope in traverse_scope(query)
        for value in scope.sources.values()
        if not isinstance(value, Scope)
    }
    assert physical == {"raw.orders", "raw.archived_orders", "raw.customers"}
    assert len(list(query.find_all(exp.RowNumber))) == 4
    assert query.find(exp.Union) is not None
    assert query.find(exp.Join) is not None
    assert query.named_selects == [
        "customer_id",
        "customer_name",
        "order_count",
        "net_revenue",
        "loyalty_adjusted_revenue",
    ]
    assert not any(name.startswith("__sj_") for name in query.named_selects)
    assert query.find(exp.Subquery) is None
    assert len(query.args["with_"].expressions) >= 10


def test_custom_layers_and_skipping_categories(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    config = root / "selectjoin.toml"
    config.write_text(
        config.read_text()
        + """
[layers.snapshots]
path = "intermediate/snapshots"
prefix = "int_"
description = "Historical records"
"""
    )
    project = Project.load(root)
    name, file = project.new_model(
        "customer_history",
        layer="snapshots",
        upstream="stg_customers",
        grain=("customer_id", "updated_at"),
    )
    assert name == "int_customer_history"
    assert file == root / "models/intermediate/snapshots/int_customer_history.py"
    reloaded = Project.load(root)
    assert reloaded.units[name].layer == "snapshots"
    assert reloaded.units[name].grain == ("customer_id", "updated_at")
    assert reloaded.units[name].dependencies == {"stg_customers"}
    # Layer categories impose no strict sequence or mandatory intermediate steps.
    reloaded.new_model("customers", layer="marts", upstream="stg_customers", grain="customer_id")
    assert Project.load(root).compile("mart_customers")


def test_cli_layer_listing_scaffolding_and_filtered_compilation(tmp_path, capsys):
    root = tmp_path / "project"
    assert main(["init", str(root), "--template", "layers"]) == 0
    assert "mart_customer_revenue" in capsys.readouterr().out
    assert main(["layers", "--project", str(root), "--json"]) == 0
    rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)}
    assert rows["staging"]["prefix"] == "stg_"
    assert rows["combine"]["models"] == 2
    assert main(["list", "--layer", "marts", "--project", str(root), "--json"]) == 0
    (row,) = json.loads(capsys.readouterr().out)
    assert row["name"] == "mart_customer_revenue"
    assert row["grain"] == ["customer_id"]
    output = root / "target"
    assert (
        main(["compile", "--layer", "marts", "--project", str(root), "--output", str(output)]) == 0
    )
    assert [path.name for path in output.iterdir()] == ["mart_customer_revenue.sql"]
    assert "FROM raw.orders" in (output / "mart_customer_revenue.sql").read_text()
    args = [
        "new",
        "order_flags",
        "--layer",
        "enrich",
        "--from",
        "stg_orders",
        "--grain",
        "order_id",
        "--project",
        str(root),
    ]
    assert main(args) == 0
    created = root / "models/intermediate/enrich/int_order_flags.py"
    assert created.is_file()
    before = created.read_text()
    assert Project.load(root).units["int_order_flags"].grain == ("order_id",)
    assert main(args) == 1
    assert created.read_text() == before
    capsys.readouterr()
    assert main(["list", "--layer", "typo", "--project", str(root)]) == 1
    assert "Unknown layer" in capsys.readouterr().err
    assert (
        main(["compile", "mart_customer_revenue", "--layer", "marts", "--project", str(root)]) == 1
    )
    assert "Choose one" in capsys.readouterr().err


@pytest.mark.parametrize(
    "config",
    [
        '[layers.bad]\npath = "../../elsewhere"',
        '[layers.bad]\npath = "/elsewhere"',
        '[layers.bad]\npath = "staging"',
        '[layers.bad]\nprefix = "_hidden"',
    ],
)
def test_invalid_layer_configuration_fails_without_creating_files(tmp_path, config):
    root = init_project(tmp_path / "project", template="layers")
    path = root / "selectjoin.toml"
    path.write_text(path.read_text() + "\n" + config)
    with pytest.raises(SelectJoinError):
        Project.load(root)
    assert not (root / "models/bad").exists()


def test_decorator_layer_must_match_folder(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    file = root / "models/staging/stg_orders.py"
    file.write_text(file.read_text().replace('layer="staging"', 'layer="marts"'))
    with pytest.raises(SelectJoinError, match="conflicts with folder layer"):
        Project.load(root)


def test_derive_adds_attributes_available_to_later_steps():
    base = Query.from_("raw.orders").select("order_id", "amount")
    added = base.derive(net_amount="amount - 1", flag=True)
    filtered = added.where(column("net_amount") > literal(0))
    next_step = filtered.derive(doubled="net_amount * 2")
    assert base.to_expression().sql() == "SELECT order_id, amount FROM raw.orders"
    assert filtered.to_expression().args["where"].this.this.name == "net_amount"
    assert filtered.to_expression().args["from_"].this.this.named_selects == [
        "*",
        "net_amount",
        "flag",
    ]
    assert next_step.to_expression().find(exp.Mul) is not None
    assert "net_amount" not in base.to_expression().named_selects
    with pytest.raises(SelectJoinError, match="separate calls"):
        base.derive(net="amount - 1", doubled="net * 2")
    with pytest.raises(SelectJoinError, match="replace output columns"):
        base.derive(amount="100")
    with pytest.raises(SelectJoinError, match="unqualified"):
        base.derive(net="orders.amount - 1")


def test_aggregate_changes_grain_and_handles_global_aggregate():
    base = Query.from_("raw.orders").derive(net_amount="amount - discount")
    grouped = base.aggregate(
        by="customer_id", revenue=fn.sum(fn.col("net_amount")), orders=fn.count()
    )
    assert grouped.to_expression().named_selects == ["customer_id", "revenue", "orders"]
    assert grouped.to_expression().args["group"].expressions[0].name == "customer_id"
    assert grouped.to_expression().args["from_"].this.this.find(exp.Sub) is not None
    assert (
        base.aggregate(revenue=fn.sum(fn.col("net_amount"))).to_expression().args.get("group")
        is None
    )
    with pytest.raises(SelectJoinError, match="named metric"):
        base.aggregate(by="customer_id")
    with pytest.raises(SelectJoinError, match="unqualified"):
        base.aggregate(by="orders.customer_id", revenue=fn.sum(fn.col("amount")))


def test_latest_per_key_ranks_then_filters_and_hides_rank_column():
    base = Query.from_("raw.orders").select("order_id", "amount", "updated_at")
    result = base.apply(latest_per_key, by="order_id", order_by=("updated_at DESC", "amount DESC"))
    tree = result.to_expression()
    assert tree.named_selects == ["order_id", "amount", "updated_at"]
    rank = tree.find(exp.Window)
    assert rank.args["partition_by"][0].name == "order_id"
    assert [ordered.this.name for ordered in rank.args["order"].expressions] == [
        "updated_at",
        "amount",
    ]
    assert all(ordered.args["desc"] for ordered in rank.args["order"].expressions)
    assert tree.args["where"].this.expression.to_py() == 1
    assert base.to_expression().find(exp.Window) is None
    with pytest.raises(SelectJoinError, match="explicit named columns"):
        Query.from_("raw.orders").apply(latest_per_key, by="order_id", order_by="updated_at DESC")
    with pytest.raises(SelectJoinError, match="explicit row ordering"):
        base.apply(latest_per_key, by="order_id", order_by=())


def test_cleaning_expression_helpers():
    assert fn.cast(fn.col("amount"), "DECIMAL(18, 2)").sql() == "CAST(amount AS DECIMAL(18, 2))"
    assert fn.lower(fn.trim(fn.col("status"))).sql() == "LOWER(TRIM(status))"


def test_new_model_scaffold_uses_the_recommended_style(tmp_path):
    project = Project.load(init_project(tmp_path / "layers", template="layers"))
    _, single = project.new_model(
        "order_flags", layer="enrich", upstream="stg_orders", grain="order_id"
    )
    text = single.read_text()
    assert text.startswith(
        'from selectjoin import model, ref, select\n\n\n@model(grain="order_id")\n'
    )
    assert "def build():\n" in text and 'inputs = ref("stg_orders")' in text
    assert "        inputs.order_id,\n" in text and ".from_(inputs)" in text
    assert "'" not in text and "ctx" not in text and "name=" not in text

    _, composite = project.new_model(
        "customer_days", layer="marts", upstream="customers", grain=("customer_id", "name")
    )
    text = composite.read_text()
    assert '@model(grain=("customer_id", "name"))' in text
    assert 'inputs = source("customers")' in text
    assert "inputs.name," in text
    # The scaffolds are valid models as written.
    reloaded = Project.load(project.root)
    assert reloaded.unit("int_order_flags").layer == "enrich"
    assert reloaded.unit("mart_customer_days").grain == ("customer_id", "name")


def test_starters_match_the_examples_and_avoid_the_older_style(tmp_path):
    from pathlib import Path

    examples = Path(__file__).resolve().parents[1] / "examples"
    for template in ("layers", "shop"):
        root = init_project(tmp_path / template, template=template)
        for file in sorted(root.rglob("*.py")):
            relative = file.relative_to(root)
            text = file.read_text()
            assert not text.startswith("\n"), relative
            assert "ctx" not in text and "Query.from_" not in text, relative
            assert "def build(" not in text or "def build()" in text or "def build(project)" in text
            assert text == (examples / template / relative).read_text(), relative
