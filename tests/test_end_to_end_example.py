import runpy
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlglot import exp, parse_one

from selectjoin import MetadataSnapshot, SelectJoinError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/scripted/end_to_end.py"


def test_discovery_through_four_layers_returns_expected_results():
    script = runpy.run_path(str(EXAMPLE))
    snapshot = script["demo_snapshot"](schema="raw")
    assert len(snapshot.tables) == 2
    assert all(table.kind == "BASE TABLE" for table in snapshot.tables)
    project = script["build_models"](snapshot)
    assert len(project.models()) == 5
    assert {model.layer for model in project.models()} == {
        "staging",
        "combine",
        "features",
        "marts",
    }
    tree = parse_one(project.compile("marts.revenue"), read="postgres")
    for table in tree.find_all(exp.Table):
        if table.db == "raw":
            table.set("this", exp.to_identifier(table.name + "_fixture"))
            table.set("db", None)
    fixtures = {
        "orders_fixture": "SELECT 1 AS order_id, ' complete ' AS status, 10 AS amount, "
        "1 AS updated_at UNION ALL SELECT 2, ' ', 150, 1",
        "archived_orders_fixture": "SELECT 1 AS order_id, ' COMPLETE ' AS status, 20 AS amount, "
        "2 AS updated_at UNION ALL SELECT 3, 'complete', 30, 1",
    }
    ctes = [
        exp.CTE(this=parse_one(query), alias=exp.TableAlias(this=exp.to_identifier(name)))
        for name, query in fixtures.items()
    ]
    tree.args["with_"].set("expressions", ctes + tree.args["with_"].expressions)
    # No tables/data are created: inputs are SELECT literals and only a SELECT runs.
    with sqlite3.connect(":memory:") as connection:
        assert set(connection.execute(tree.sql(dialect="sqlite")).fetchall()) == {
            ("complete", 0, 2, 50),
            ("unknown", 1, 1, 150),
        }


def test_demo_cli_and_offline_replay_generate_identical_sql(tmp_path):
    first, second = tmp_path / "demo", tmp_path / "replay"
    for args in (
        ("--demo", "--output", str(first)),
        ("--snapshot", str(first / "metadata.json"), "--output", str(second)),
    ):
        result = subprocess.run(
            [sys.executable, str(EXAMPLE), *args], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
        assert "Generated 5 SQL files" in result.stdout
    assert MetadataSnapshot.load(first / "metadata.json") == MetadataSnapshot.load(
        second / "metadata.json"
    )
    assert {path.relative_to(first): path.read_text() for path in first.rglob("*.sql")} == {
        path.relative_to(second): path.read_text() for path in second.rglob("*.sql")
    }
    result = subprocess.run(
        [sys.executable, str(EXAMPLE), "--demo", "--output", str(first)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Choose a new output directory" in result.stderr


def test_live_discovery_requires_explicit_connection_and_demo_reports_missing_scope(monkeypatch):
    script = runpy.run_path(str(EXAMPLE))
    monkeypatch.delenv("SELECTJOIN_DEMO_DSN", raising=False)
    with pytest.raises(SelectJoinError, match="SELECTJOIN_DEMO_DSN"):
        script["postgres_snapshot"](schema="raw")
    with pytest.raises(SelectJoinError, match="not returned by discovery"):
        script["build_models"](script["demo_snapshot"](schema="other"), schema="other")
