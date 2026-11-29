from pathlib import Path
from textwrap import indent

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify

from selectjoin import Incremental, Project, SelectJoinError, SQLQuery, model, ref, select, source

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def project_root(tmp_path):
    root = tmp_path / "project"
    (root / "sources").mkdir(parents=True)
    (root / "models").mkdir()
    (root / "selectjoin.toml").write_text('dialect = "duckdb"\n')
    (root / "sources/orders.py").write_text("""from selectjoin import select, source, table

@source
def build():
    orders = table("raw.orders", schema={
        "id": "BIGINT", "customer_id": "BIGINT", "amount": "DECIMAL(18, 2)",
        "status": "VARCHAR", "updated_at": "TIMESTAMP",
    })
    return select(
        orders.id, orders.customer_id, orders.amount, orders.status, orders.updated_at
    ).from_(orders)
""")
    return root


def add_model(root, body, *, name="result", arguments="", options="", imports=""):
    (root / f"models/{name}.py").write_text(
        "from selectjoin import model, select, source, ref, row_number, lag, count\n"
        + imports
        + f"\n@model({options})\ndef build({arguments}):\n"
        + indent(body, "    ")
        + "\n"
    )


def test_sql_clauses_columns_and_join_expectation(project_root):
    add_model(
        project_root,
        """orders = source("orders").alias("o")
customers = ref("customers").alias("c")
return (
    select(customers.country, orders.amount.sum().as_("revenue"), count().as_("orders"))
    .from_(orders)
    .join(customers, on=orders.customer_id == customers.customer_id,
          how="left", relationship="many_to_one")
    .group_by(customers.country)
    .having(orders.amount.sum() > 0)
    .order_by(customers.country)
)""",
    )
    (
        project_root / "sources/customers.py"
    ).write_text("""from selectjoin import select, source, table
@source
def build():
    customers = table("raw.customers", schema={"customer_id": "BIGINT", "country": "VARCHAR"})
    return select(customers.customer_id, customers.country).from_(customers)
""")
    project = Project.load(project_root)
    tree = parse_one(project.compile("result"), read="duckdb")
    assert tree.named_selects == ["country", "revenue", "orders"]
    assert tree.find(exp.Join).args["side"] == "LEFT"
    assert project.unit("result").dependencies == {"orders", "customers"}
    assert project.inspect("result")["join_relationships"] == [
        {"relation": "c", "relationship": "many_to_one", "verified": False}
    ]


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_named_component_steps_and_qualify_keep_scope_and_outputs(project_root, dialect):
    (project_root / "components").mkdir()
    (project_root / "components/cleaning.py").write_text("""from selectjoin import select

def normalized_status(status):
    return status.trim().lower()

def clean(orders):
    return select(
        orders.id, orders.amount,
        normalized_status(orders.status).as_("status"), orders.updated_at,
    ).from_(orders)
""")
    add_model(
        project_root,
        """cleaned = clean(source("orders")).cte("clean_orders")
return (
    select(cleaned.id, cleaned.amount, cleaned.status)
    .from_(cleaned)
    .where(cleaned.id.is_not_null())
    .qualify(row_number().over(
        partition_by=[cleaned.id], order_by=[cleaned.updated_at.desc(), cleaned.amount.desc()]
    ) == 1)
)""",
        imports="from ..components.cleaning import clean\n",
    )
    project = Project.load(project_root)
    tree = parse_one(project.compile("result", dialect=dialect), read=dialect)
    assert tree.named_selects == ["id", "amount", "status"]
    assert tree.find(exp.Subquery) is None
    assert tree.find(exp.Qualify) is None
    assert tree.find(exp.RowNumber) is not None
    assert "clean_orders" in [cte.alias for cte in tree.args["with_"].expressions]
    qualify(
        tree.copy(),
        dialect=dialect,
        schema={
            "raw.orders": {
                "id": "BIGINT",
                "customer_id": "BIGINT",
                "amount": "DECIMAL",
                "status": "VARCHAR",
                "updated_at": "TIMESTAMP",
            }
        },
    )
    # Component edits are reloaded even for ordinary Python imports.
    helper = project_root / "components/cleaning.py"
    helper.write_text(helper.read_text().replace("status.trim().lower()", "status.trim()"))
    assert "LOWER" not in Project.load(project_root).compile("result")


@pytest.mark.parametrize(
    "body, message",
    [
        ('return select(orders.id, orders.amount.sum().as_("total")).from_(orders)', "not grouped"),
        (
            'return select(orders.id, orders.status, orders.amount.sum().as_("total"))'
            ".from_(orders).group_by(orders.id)",
            "not grouped",
        ),
        ("return select(orders.id).from_(orders).where(orders.amount.sum() > 0)", "where cannot"),
        ("return select(orders.id).from_(orders).where(row_number().over() == 1)", "where cannot"),
        ("return select(orders.id).from_(orders).group_by(orders.amount.sum())", "group_by cannot"),
        (
            'return select(orders.id).from_(orders).join(source("orders").alias("other"))',
            "requires on=",
        ),
        ("return select(orders.missing).from_(orders)", "Unknown column"),
        ("return select(orders.id, orders.id).from_(orders)", "unique names"),
    ],
)
def test_invalid_structure_is_rejected(project_root, body, message):
    add_model(project_root, 'orders = source("orders")\n' + body)
    with pytest.raises(SelectJoinError, match=message):
        Project.load(project_root)


def test_expression_grouping_and_window_after_aggregation(project_root):
    add_model(
        project_root,
        """orders = source("orders")
return (
    select(orders.status.lower().as_("status"), orders.amount.sum().as_("total"),
           orders.amount.sum().sum().over().as_("all_statuses_total"))
    .from_(orders).group_by(orders.status.lower())
)""",
    )
    project = Project.load(project_root)
    assert project.inspect("result")["columns"]["all_statuses_total"] != "UNKNOWN"


def test_cte_is_a_stage_boundary_and_query_branches_are_independent(project_root):
    add_model(
        project_root,
        """orders = source("orders")
base = select(orders.id, orders.amount).from_(orders)
limited = base.limit(10).cte("first_ten")
return select(limited.id).from_(limited).where(limited.amount > 100)""",
    )
    project = Project.load(project_root)
    tree = parse_one(project.compile("result"))
    limited = next(cte for cte in tree.args["with_"].expressions if cte.alias == "first_ten")
    assert limited.this.args.get("limit") is not None
    assert limited.this.args.get("where") is None
    assert tree.args["where"].find(exp.GT)
    base = select("1 AS id")
    assert isinstance(base.limit(1), SQLQuery)
    assert base.to_expression().args.get("limit") is None


def test_context_is_scoped_and_legacy_builders_still_work(project_root):
    add_model(project_root, 'return select("id").from_(run.ref("orders"))', arguments="run")
    assert Project.load(project_root).unit("result").dependencies == {"orders"}
    with pytest.raises(SelectJoinError, match="inside build"):
        source("orders")
    add_model(project_root, 'raise ValueError("bad builder")')
    with pytest.raises(SelectJoinError, match="bad builder"):
        Project.load(project_root)
    with pytest.raises(SelectJoinError, match="inside build"):
        ref("orders")


def test_source_reference_kind_and_builder_signature_are_checked(project_root):
    add_model(project_root, 'return select("id").from_(source("orders"))', name="first")
    add_model(project_root, 'return select("id").from_(source("first"))')
    with pytest.raises(SelectJoinError, match="references a model"):
        Project.load(project_root)
    add_model(project_root, 'return select("1")', arguments="run, another")
    with pytest.raises(SelectJoinError, match=r"build\(\) or build\(run\)"):
        Project.load(project_root)


@pytest.mark.parametrize(
    "settings",
    [
        {"key": ()},
        {"key": None},
        {"key": ("id", "id")},
        {"key": (True,)},
        {"key": "id", "strategy": "append"},
        {"key": "id", "partition_by": "day", "window": "daily"},
        {"key": "id", "window": "daily"},
    ],
)
def test_incremental_options_are_validated(settings):
    with pytest.raises(SelectJoinError):
        Incremental(**settings)


def test_incremental_configuration_compiles_merge_and_full_history():
    root = EXAMPLES / "incremental"
    project = Project.load(root, as_of="2026-10-10")
    source_query = project.unit("events").query
    assert source_query.args.get("where") is None
    unit = project.unit("stg_events")
    assert unit.unique_key == ("event_id", "occurred_at")
    assert unit.layer == "staging"
    assert unit.windows == ("daily",)
    for dialect in ("duckdb", "postgres"):
        tree = parse_one(project.materialize("stg_events", dialect=dialect), read=dialect)
        assert isinstance(tree, exp.Merge)
        assert tree.find(exp.Subquery) is None
        incoming = next(
            cte for cte in tree.args["with_"].expressions if cte.alias == "incoming_events"
        )
        assert incoming.this.args["where"].find(exp.GTE)
        assert incoming.this.args["where"].find(exp.LT)
    full = Project.load(root, as_of="2026-10-10", full_refresh=True)
    tree = parse_one(full.materialize("stg_events"))
    assert isinstance(tree, exp.Create)
    assert tree.find(exp.GTE) is None
    with pytest.raises(SelectJoinError, match="do not mix"):
        model(materialization=Incremental(key="id"), unique_key="id")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_qualify_filters_before_distinct_order_and_limit(project_root, dialect):
    add_model(
        project_root,
        """orders = source("orders").alias("o")
return (
    select(orders.id, orders.amount)
    .from_(orders)
    .qualify(
        (row_number().over(partition_by=[orders.id], order_by=[orders.updated_at.desc()]) == 1)
        & (orders.amount > 100)
    )
    .distinct().order_by("1 DESC").limit(5)
)""",
    )
    project = Project.load(project_root)
    tree = parse_one(project.compile("result", dialect=dialect), read=dialect)
    assert tree.args["limit"].expression.to_py() == 5
    assert tree.args["distinct"]
    assert tree.args["order"].expressions[0].this.name == "id"
    ranked = next(
        cte.this for cte in tree.args["with_"].expressions if cte.this.find(exp.RowNumber)
    )
    assert ranked.args.get("limit") is None
    assert ranked.args.get("distinct") is None
    assert tree.args["where"].find(exp.GT)
    qualify(
        tree.copy(),
        dialect=dialect,
        schema={
            "raw.orders": {
                "id": "BIGINT",
                "customer_id": "BIGINT",
                "amount": "DECIMAL",
                "status": "VARCHAR",
                "updated_at": "TIMESTAMP",
            }
        },
    )


def test_packaged_starters_use_sql_api_and_generate_incremental_sql(tmp_path, capsys):
    from selectjoin.cli import main
    from selectjoin.starter import init_project

    root = init_project(tmp_path / "layers", template="layers")
    assert "def build():" in (root / "models/staging/stg_orders.py").read_text()
    assert "normalize_status" in (root / "components/orders.py").read_text()
    assert Project.load(root).inspect("stg_orders")["columns"]["gross_amount"] == "DECIMAL(18, 2)"
    incremental = tmp_path / "incremental"
    assert main(["init", str(incremental), "--template", "incremental"]) == 0
    assert "selectjoin compile stg_events" in capsys.readouterr().out
    project = Project.load(incremental, as_of="2026-10-10")
    assert len(project.units) == 2
    assert isinstance(parse_one(project.materialize("stg_events")), exp.Merge)
