"""The CLI is styled for a person in a terminal and plain for everything else."""

import io
import json

import pytest

from selectjoin import terminal
from selectjoin.cli import main
from selectjoin.starter import init_project


@pytest.fixture
def screen(monkeypatch):
    """Pretend stdout and stderr are a terminal, and record what is drawn."""
    from rich.console import Console

    out = Console(file=io.StringIO(), record=True, width=120, force_terminal=True, highlight=False)
    monkeypatch.setattr(terminal, "pretty", lambda stream=None: True)
    monkeypatch.setattr(terminal, "console", lambda err=False: out)
    return out


def _edit(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def test_styling_needs_a_terminal_and_can_be_turned_off(monkeypatch):
    assert terminal.pretty(io.StringIO()) is False
    assert terminal.pretty(_Terminal()) is True
    monkeypatch.setenv("TERM", "dumb")
    assert terminal.pretty(_Terminal()) is False
    monkeypatch.delenv("TERM")
    monkeypatch.setattr(terminal, "PLAIN", True)
    assert terminal.pretty(_Terminal()) is False


def test_plain_flag_is_reset_on_every_run(tmp_path, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    assert main(["--plain", "check", "--project", str(root)]) == 0
    assert terminal.PLAIN is True
    assert main(["check", "--project", str(root)]) == 0
    assert terminal.PLAIN is False
    assert capsys.readouterr().out.count("OK: 11 sources/models validated (duckdb).") == 2


def test_terminal_output_is_styled(tmp_path, screen, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    project = ["--project", str(root)]

    assert main(["check", *project]) == 0
    assert "✓ 11 sources/models validated (duckdb)." in screen.export_text()

    assert main(["list", *project]) == 0
    listing = screen.export_text()
    assert (
        "Layer" in listing and "Direct upstream" in listing and "mart_customer_revenue" in listing
    )
    assert "LAYER        NAME" not in listing

    assert main(["inspect", "stg_orders", *project]) == 0
    shown = screen.export_text()
    assert "stg_orders · staging · view" in shown and "Column" in shown and "BIGINT" in shown

    assert main(["compile", "stg_customers", "--local", *project]) == 0
    assert "SELECT" in screen.export_text()

    assert main([]) == 0
    overview = screen.export_text()
    assert "Start" in overview and "init            Create a runnable example project" in overview
    assert "--plain" in overview
    # Nothing went around the styled console.
    assert capsys.readouterr().out == ""


def test_terminal_errors_show_where_and_what_to_try(tmp_path, screen):
    root = init_project(tmp_path / "layers", template="layers")
    staging = root / "models" / "staging"
    _edit(
        staging / "stg_customers.py",
        "normalized.customer_name.asc()",
        "normalized.customer_nam.asc()",
    )
    assert main(["check", "--project", str(root)]) == 1
    shown = screen.export_text()
    assert "✗ models/staging/stg_customers.py:" in shown
    assert "Did you mean 'customer_name'?" in shown
    assert "Error:" not in shown

    _edit(staging / "stg_archived_orders.py", 'grain="order_id"', 'grain="order_idd"')
    assert main(["check", "--project", str(root)]) == 1
    shown = screen.export_text()
    assert "✗ 2 problems found" in shown and "1. " in shown and "2. " in shown


def test_json_and_piped_sql_are_never_styled(tmp_path, screen, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    project = ["--project", str(root)]
    assert main(["list", "--json", *project]) == 0
    assert main(["check", "--json", *project]) == 0
    written = capsys.readouterr().out
    rows, _, result = written.rpartition("{")
    assert json.loads(rows)[0]["name"] == "archived_orders"
    assert json.loads("{" + result)["ok"] is True
    assert screen.export_text() == ""

    target = tmp_path / "out.sql"
    assert main(["compile", "stg_orders", "--output", str(target), *project]) == 0
    assert target.read_text().startswith("WITH") and "\x1b[" not in target.read_text()
