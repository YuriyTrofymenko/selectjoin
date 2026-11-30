import json
import subprocess

import pytest

from selectjoin import Project
from selectjoin.cli import main
from selectjoin.diffing import compare, contract
from selectjoin.starter import init_project

MART = "models/marts/mart_customer_revenue.py"


def _break_mart(root):
    """Drop one output column, add another, and change the grain."""
    path = root / MART
    path.write_text(
        path.read_text()
        .replace('grain="customer_id"', 'grain=("customer_id", "customer_name")')
        .replace(
            'fn.sum(orders.loyalty_adjusted_amount).as_("loyalty_adjusted_revenue"),',
            'fn.sum(orders.net_amount).as_("gross_revenue"),',
        )
    )


def test_contract_describes_owned_units(tmp_path):
    shape = contract(Project.load(init_project(tmp_path / "layers", template="layers")))
    assert shape["version"] == 1 and shape["dialect"] == "duckdb"
    assert len(shape["units"]) == 11
    mart = shape["units"]["mart_customer_revenue"]
    assert mart["kind"] == "model" and mart["grain"] == ["customer_id"]
    assert mart["relation"] == "mart_customer_revenue" and mart["materialization"] == "view"
    assert mart["columns"]["net_revenue"] == "DECIMAL(18, 2)"


def test_compare_classifies_every_kind_of_change():
    def unit(**overrides):
        base = {"kind": "model", "relation": "a", "materialization": "view", "grain": ["id"]}
        return {**base, "columns": {"id": "INT", "name": "TEXT"}, **overrides}

    old = {"units": {"a": unit(), "gone": unit(), "loose": unit(columns=None)}}
    new = {
        "units": {
            "a": unit(
                relation="mart.a",
                materialization="table",
                grain=[],
                columns={"id": "BIGINT", "label": "TEXT"},
            ),
            "fresh": unit(),
            "loose": unit(),
        }
    }
    found = {(c["unit"], c["change"], c["column"]): c["breaking"] for c in compare(old, new)}
    assert found == {
        ("a", "relation_changed", None): True,
        ("a", "grain_changed", None): True,
        ("a", "column_removed", "name"): True,
        ("a", "column_type_changed", "id"): True,
        ("gone", "unit_removed", None): True,
        ("a", "materialization_changed", None): False,
        ("a", "column_added", "label"): False,
        ("fresh", "unit_added", None): False,
        ("loose", "columns_unknown", None): False,
    }
    assert [c["breaking"] for c in compare(old, new)] == [True] * 5 + [False] * 4
    assert compare(old, old) == []


def test_diff_against_a_saved_contract(tmp_path, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    saved = tmp_path / "contract.json"
    assert main(["contract", "--project", str(root), "--output", str(saved)]) == 0
    assert main(["contract", "--project", str(root), "--output", str(saved)]) == 1
    capsys.readouterr()
    assert main(["diff", "--project", str(root), "--against", str(saved)]) == 0
    assert "No changes to any unit's shape" in capsys.readouterr().out

    _break_mart(root)
    assert main(["diff", "--project", str(root), "--against", str(saved)]) == 1
    output = capsys.readouterr().out
    assert "2 breaking, 1 other." in output
    assert (
        "BREAKING  mart_customer_revenue  grain customer_id -> customer_id, customer_name" in output
    )
    assert "column removed: loyalty_adjusted_revenue (DECIMAL(18, 2))" in output
    assert "ok        mart_customer_revenue  column added: gross_revenue" in output

    assert main(["diff", "--project", str(root), "--against", str(saved), "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["breaking"] == 2 and len(result["changes"]) == 3
    assert result["changes"][0]["breaking"] is True


def test_diff_against_a_git_ref(tmp_path, capsys):
    repo = tmp_path / "repo"
    root = init_project(repo / "warehouse", template="layers")

    def git(*args):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
        subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    assert main(["diff", "--project", str(root), "--against", "HEAD"]) == 0
    capsys.readouterr()

    _break_mart(root)
    assert main(["diff", "--project", str(root), "--against", "HEAD"]) == 1
    assert "Since HEAD: 2 breaking, 1 other." in capsys.readouterr().out
    # The working tree is left alone: the edit is still there.
    assert "gross_revenue" in (root / MART).read_text()

    assert main(["diff", "--project", str(root), "--against", "no-such-ref"]) == 1
    assert "Cannot read the project at git ref 'no-such-ref'" in capsys.readouterr().err


def test_diff_outside_git_explains_the_contract_file(tmp_path, capsys, monkeypatch):
    root = init_project(tmp_path / "layers", template="layers")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert main(["diff", "--project", str(root), "--against", "main"]) == 1
    assert "selectjoin contract --output FILE" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["diff", "--project", str(root)])
