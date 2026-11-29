from datetime import timedelta, timezone
from pathlib import Path

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from selectjoin import Project, SelectJoinError, model
from selectjoin.cli import main
from selectjoin.project import Unit
from selectjoin.windows import resolve_windows

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "incremental"


def test_last_full_day_with_overlap_is_half_open_and_repeatable():
    window = resolve_windows(
        {"windows": {"daily": {"overlap_hours": 6}}}, as_of="2026-10-10T17:30:00Z"
    )["daily"]
    assert window.start.isoformat() == "2026-10-08T18:00:00+00:00"
    assert window.end.isoformat() == "2026-10-10T00:00:00+00:00"
    predicate = window.predicate("occurred_at").tree
    assert isinstance(predicate.this, exp.GTE)
    assert isinstance(predicate.expression, exp.LT)
    assert all(col.parent.__class__ in (exp.GTE, exp.LT) for col in predicate.find_all(exp.Column))


@pytest.mark.parametrize("anchor, hours", [("2026-03-30", 23), ("2026-10-26", 25)])
def test_calendar_days_and_elapsed_overlap_across_dst(anchor, hours):
    config = {"windows": {"daily": {"timezone": "Europe/Berlin", "overlap_hours": 2}}}
    window = resolve_windows(config, as_of=anchor)["daily"]
    elapsed = window.end.astimezone(timezone.utc) - window.start.astimezone(timezone.utc)
    assert elapsed == timedelta(hours=hours + 2)


def test_explicit_range_and_naive_timestamp_contract():
    config = {
        "windows": {
            "daily": {"start": "2026-10-01", "end": "2026-10-05", "timestamp_type": "TIMESTAMP"}
        }
    }
    window = resolve_windows(config, as_of="2026-11-01")["daily"]
    assert window.start.day == 1 and window.end.day == 5
    assert "+00:00" not in window.predicate("occurred_at").tree.sql()
    assert "TIMESTAMPTZ" not in window.predicate("occurred_at").tree.sql()


@pytest.mark.parametrize(
    "settings",
    [
        {"days": 0},
        {"days": True},
        {"overlap_hours": -1},
        {"overlap_hours": float("nan")},
        {"timezone": "unknown/invalid"},
        {"start": "2026-01-01"},
        {"start": "2026-10-05", "end": "2026-10-01"},
        {"timestamp_type": "DATE"},
        {"overlap_huors": 1},
    ],
)
def test_invalid_window_settings_are_actionable(settings):
    with pytest.raises(SelectJoinError):
        resolve_windows({"windows": {"daily": settings}}, as_of="2026-10-10")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_incremental_merge_bounds_source_and_target_without_subqueries(dialect):
    project = Project.load(EXAMPLE, as_of="2026-10-10")
    generated = project.materialize("stg_events", dialect=dialect)
    tree = parse_one(generated, read=dialect)
    assert isinstance(tree, exp.Merge)
    assert tree.find(exp.Subquery) is None
    assert tree.args["using"].name == "incremental_batch"
    assert tree.args["on"].find(exp.GTE).this.table == "target"
    assert tree.args["on"].find(exp.LT).this.table == "target"
    assert "2026-10-08 18:00:00+00:00" in generated
    assert len(list(tree.find_all(exp.When))) == 2
    source = tree.args["with_"].expressions[0].this
    assert source.args.get("where") is None
    batch = next(
        cte.this for cte in tree.args["with_"].expressions if cte.alias == "incoming_events"
    )
    assert batch.args["where"].find(exp.Column).name == "occurred_at"
    assert project.compile("stg_events", dialect=dialect) == project.compile(
        "stg_events", dialect=dialect
    )
    assert project.inspect("stg_events")["windows"][0]["name"] == "daily"


def test_full_refresh_has_no_date_predicate_and_generates_create_table():
    project = Project.load(EXAMPLE, as_of="2026-10-10", full_refresh=True)
    tree = parse_one(project.materialize("stg_events"), read="duckdb")
    assert isinstance(tree, exp.Create) and tree.args["kind"] == "TABLE"
    assert tree.find(exp.GTE) is None
    assert project.inspect("stg_events")["full_refresh"]


def test_incremental_requires_keys_and_preserves_immutable_partition_identity():
    with pytest.raises(SelectJoinError, match="unique_key"):
        model(materialization="incremental")
    with pytest.raises(SelectJoinError, match="immutable"):
        model(
            materialization="incremental", unique_key="id", partition_by="event_at", window="daily"
        )
    with pytest.raises(SelectJoinError, match="supports duckdb and postgres"):
        Project.load(EXAMPLE).materialize("stg_events", dialect="sqlite")


def test_cli_as_of_and_full_refresh_generate_only_sql(capsys):
    args = ["--project", str(EXAMPLE), "--as-of", "2026-10-10", "--materialize"]
    assert main(["compile", "stg_events", *args]) == 0
    assert "MERGE INTO" in capsys.readouterr().out
    assert main(["compile", "stg_events", "--full-refresh", *args]) == 0
    assert "CREATE TABLE" in capsys.readouterr().out
    assert main(["compile", "stg_events", "--as-of", "bad", "--project", str(EXAMPLE)]) == 1
    assert "ISO date" in capsys.readouterr().err


def test_compiler_hoists_pipeline_steps_preserving_limit_and_alias_scope(tmp_path):
    from selectjoin.starter import init_project

    root = init_project(tmp_path / "project", template="layers")
    (root / "models" / "limited.py").write_text("""from selectjoin import model
@model
def build(ctx):
    return ctx.query("stg_orders").limit(10).where(lambda row: row.c.gross_amount > 100)
""")
    project = Project.load(root)
    tree = parse_one(project.compile("limited", readable=True), read="duckdb")
    assert tree.find(exp.Subquery) is None
    limited = [cte for cte in tree.args["with_"].expressions if cte.this.args.get("limit")]
    assert len(limited) == 1
    assert limited[0].this.args.get("where") is None
    assert tree.args["where"].find(exp.GT) is not None
    assert tree.args["from_"].this.name == limited[0].alias
    qualified = qualify(
        tree.copy(),
        schema={
            "raw.orders": {
                "order_id": "BIGINT",
                "customer_id": "BIGINT",
                "amount": "DECIMAL",
                "discount": "DECIMAL",
                "status": "VARCHAR",
                "ordered_at": "TIMESTAMP",
                "updated_at": "TIMESTAMP",
            }
        },
        dialect="duckdb",
        validate_qualify_columns=False,
    )
    assert qualified.named_selects
    assert all(
        not isinstance(scope.expression.parent, exp.Subquery) for scope in traverse_scope(tree)
    )


def test_large_lineage_is_bounded_without_compiling_inventory(tmp_path, monkeypatch):
    units, analysis = {}, {}
    for index in range(2000):
        name = f"node_{index:04}"
        dependencies = frozenset({f"node_{index - 1:04}"}) if index else frozenset()
        units[name] = Unit(
            name, "model", tmp_path / (name + ".py"), exp.select("1 AS id"), dependencies, ""
        )
        analysis[name] = {
            "validated_inputs": True,
            "columns": {"id": "INT"},
            "edges": [
                {"from_model": parent, "from_column": "id", "to_model": name, "to_column": "id"}
                for parent in dependencies
            ],
        }
    project = Project(tmp_path, "duckdb", units)
    project._analysis = analysis
    assert len(project.order("node_1999")) == 2000
    monkeypatch.setattr(
        project, "compile", lambda *args, **kwargs: pytest.fail("Inventory compiled SQL")
    )
    inventory = project.lineage(include_columns=False)
    assert len(inventory["nodes"]) == 2000 and not inventory["column_edges"]
    assert project.inspect("node_1000", include_expanded=False)["expanded_sql"] is None
    graph = project.lineage("node_1000", depth=1, limit=50)
    assert {node["name"] for node in graph["nodes"]} == {"node_0999", "node_1000", "node_1001"}
    assert graph["boundary_edges"] == 2
    downstream = project.lineage("node_1000", "id", depth=2, direction="downstream", limit=50)
    assert len(downstream["column_edges"]) == 2
    limited = project.lineage("node_1000", depth=10, limit=4)
    assert limited["visible_count"] == 4 and limited["limited"]
    with pytest.raises(SelectJoinError, match="depth"):
        project.lineage("node_1000", depth=0)

    # Thousands of siblings still obey the node budget at a single hop.
    from dataclasses import replace

    for name, unit in list(units.items())[1:]:
        units[name] = replace(unit, dependencies=frozenset({"node_0000"}))
    fanout = project.lineage(
        "node_0000", depth=1, direction="downstream", limit=25, include_columns=False
    )
    assert len(fanout["nodes"]) == 25 and len(fanout["ref_edges"]) == 24
    assert fanout["limited"] and fanout["boundary_edges"] == 1975


def test_readable_cte_names_do_not_shadow_local_ctes(tmp_path):
    from selectjoin.starter import init_project

    root = init_project(tmp_path / "project", template="layers")
    (root / "models" / "colliding.py").write_text("""from selectjoin import Query, model, select
@model
def build(ctx):
    return Query.from_(ctx.ref("orders")).select("order_id").with_(
        "orders", as_=select("1 AS dummy"))
""")
    tree = parse_one(Project.load(root).compile("colliding"), read="duckdb")
    aliases = [cte.alias for cte in tree.args["with_"].expressions]
    assert len(aliases) == len(set(aliases))
    assert tree.args["from_"].this.name != "orders"
    physical = {
        table.sql()
        for scope in traverse_scope(tree)
        for table in scope.sources.values()
        if isinstance(table, exp.Table)
    }
    assert physical == {"raw.orders"}


def test_concise_scalar_subqueries_and_table_functions_remain_valid():
    from selectjoin.rendering import cte_query

    tree = cte_query(parse_one("SELECT (SELECT MAX(id) FROM raw.events) AS maximum", read="duckdb"))
    assert tree.find(exp.Subquery) is not None
    function = cte_query(parse_one("SELECT * FROM UNNEST([1, 2, 3])", read="duckdb"))
    assert function.sql(dialect="duckdb")
