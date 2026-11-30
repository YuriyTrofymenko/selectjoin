import json
import sqlite3
import subprocess
import sys

import pytest

from selectjoin import Project
from selectjoin.cli import main
from selectjoin.starter import init_project


def test_cli_init_list_check_compile_and_deps(tmp_path, capsys):
    root = tmp_path / "shop"
    assert main(["init", str(root), "--template", "shop"]) == 0
    assert "Created project" in capsys.readouterr().out
    assert main(["list", "--project", str(root), "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 5
    assert {row["kind"] for row in rows} == {"source", "model"}
    assert main(["check", "--project", str(root)]) == 0
    assert "OK: 5" in capsys.readouterr().out
    assert main(["compile", "customer_revenue", "--project", str(root)]) == 0
    assert "FROM raw.orders" in capsys.readouterr().out
    assert (
        main(["deps", "orders", "--downstream", "--direct", "--json", "--project", str(root)]) == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "name": "orders",
        "downstream": ["completed_orders"],
    }


def test_output_files_are_not_overwritten_and_all_preflight(tmp_path, capsys):
    root = init_project(tmp_path / "shop", template="shop")
    output = tmp_path / "target"
    existing = output / "high_value_customers.sql"
    existing.parent.mkdir()
    existing.write_text("my existing SQL\n")
    args = ["compile", "--all", "--project", str(root), "--output", str(output)]
    assert main(args) == 1
    assert existing.read_text() == "my existing SQL\n"
    assert list(output.iterdir()) == [existing]
    assert "already exists" in capsys.readouterr().err
    assert main([*args, "--force"]) == 0
    assert len(list(output.glob("*.sql"))) == 5
    assert '"total_revenue" >= 1000' in existing.read_text()


def test_init_preserves_existing_files(tmp_path, capsys):
    readme = tmp_path / "README.md"
    readme.write_text("Keep this")
    assert main(["init", str(tmp_path)]) == 1
    assert "Refusing to replace" in capsys.readouterr().err
    assert readme.read_text() == "Keep this"
    assert not (tmp_path / "selectjoin.toml").exists()


def test_discovery_and_useful_errors(tmp_path, capsys, monkeypatch):
    root = init_project(tmp_path / "shop", template="shop")
    monkeypatch.chdir(root / "models")
    assert main(["compile", "orders"]) == 0
    assert "FROM raw.orders" in capsys.readouterr().out
    assert main(["compile", "typo"]) == 1
    error = capsys.readouterr().err
    assert "Unknown model or source 'typo'" in error
    assert "Traceback" not in error
    assert main(["compile"]) == 1
    assert "Choose one" in capsys.readouterr().err
    assert main(["compile", "orders", "--all"]) == 1
    assert "Choose one" in capsys.readouterr().err


def test_real_module_entrypoint_in_another_directory(tmp_path):
    root = init_project(tmp_path / "shop", template="shop")
    result = subprocess.run(
        [sys.executable, "-m", "selectjoin", "compile", "customer_revenue"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert 'SUM("completed_orders"."amount") AS "total_revenue"' in result.stdout


def test_invalid_output_dialect_fails_without_writing(tmp_path, capsys):
    root = init_project(tmp_path / "shop", template="shop")
    output = tmp_path / "out.sql"
    assert (
        main(
            [
                "compile",
                "orders",
                "--project",
                str(root),
                "--dialect",
                "typo",
                "--output",
                str(output),
            ]
        )
        == 1
    )
    assert "Cannot compile" in capsys.readouterr().err
    assert not output.exists()


def test_default_init_has_a_model_and_short_next_steps(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["init", "first_project"]) == 0
    message = capsys.readouterr().out
    # Next steps use the path as typed, not a long absolute one.
    assert message == (
        "Created project: first_project\n"
        "Next:\n"
        "  cd first_project\n"
        "  selectjoin check\n"
        "  selectjoin compile stg_orders\n"
    )
    project = Project.load(tmp_path / "first_project")
    assert set(project.units) == {"orders", "stg_orders"}
    assert main(["init", "x", "--bare", "--template", "layers"]) == 1
    assert "--bare applies to the minimal starter" in capsys.readouterr().err


def test_bare_init_has_one_source_and_runnable_build(tmp_path, capsys):
    root = tmp_path / "minimal"
    assert main(["init", str(root), "--bare"]) == 0
    message = capsys.readouterr().out
    assert "selectjoin compile orders" in message
    project = Project.load(root)
    assert list(project.units) == ["orders"]
    assert not project.models()
    assert not (root / "components").exists()
    result = subprocess.run(
        [sys.executable, str(root / "build.py")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert 'FROM "raw"."orders"' in result.stdout
    assert "No models yet" in result.stdout
    assert not (root / "target").exists()


def test_staging_init_compiles_and_normalizes_without_changing_rows(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--include-staging"]) == 0
    assert "selectjoin compile stg_orders" in capsys.readouterr().out
    project = Project.load(tmp_path)
    assert set(project.units) == {"orders", "stg_orders"}
    assert [unit.name for unit in project.models(layer="staging")] == ["stg_orders"]
    assert project.unit("stg_orders").dependencies == {"orders"}
    assert project.unit("stg_orders").grain == ()
    assert '"normalized_order_status" AS (' in project.compile("stg_orders")
    assert list(project.columns("stg_orders")) == [
        "order_id",
        "customer_id",
        "status",
        "amount",
        "ordered_at",
    ]
    # SELECT-only fixture: exercise duplicates, NULLs, blanks and untouched values.
    compiled = project.compile("stg_orders").replace(
        'FROM "raw"."orders"', "FROM input_orders AS orders"
    )
    fixture = (
        "input_orders(order_id, customer_id, status, amount, ordered_at) AS "
        "(VALUES (1, 10, ' Completed ', 12.5, '2026-01-01'), "
        "(1, 10, '   ', NULL, '2026-01-02'), "
        "(2, 20, NULL, -5, '2026-01-03'))"
    )
    with sqlite3.connect(":memory:") as connection:
        rows = connection.execute(compiled.replace("WITH ", f"WITH {fixture}, ", 1)).fetchall()
    assert rows == [
        (1, 10, "completed", 12.5, "2026-01-01"),
        (1, 10, None, None, "2026-01-02"),
        (2, 20, None, -5, "2026-01-03"),
    ]
    assert main(["check", "--project", str(tmp_path)]) == 0
    capsys.readouterr()


def test_staging_build_regenerates_only_with_explicit_overwrite(tmp_path):
    root = init_project(tmp_path / "staging", include_staging=True)
    command = [sys.executable, str(root / "build.py")]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    output = root / "target/sql/stg_orders.sql"
    original = output.read_text()
    assert "LOWER" in original
    component = root / "components/staging.py"
    component.write_text(component.read_text().replace(".lowercase_text(", ".uppercase_text("))
    refused = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert refused.returncode == 1
    assert "Refusing to replace" in refused.stderr
    assert "Traceback" not in refused.stderr
    assert output.read_text() == original
    rebuilt = subprocess.run(
        [*command, "--overwrite"], cwd=tmp_path, capture_output=True, text=True
    )
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert "UPPER" in output.read_text()
    assert "LOWER" not in output.read_text()


def test_minimal_build_follows_renamed_sources_and_supports_help(tmp_path):
    root = init_project(tmp_path / "minimal")
    (root / "sources/orders.py").rename(root / "sources/events.py")
    source = root / "sources/events.py"
    source.write_text(source.read_text().replace('name="orders"', 'name="events"'))
    command = [sys.executable, str(root / "build.py")]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "declared events input" in result.stdout
    assert 'FROM "raw"."orders"' in result.stdout
    help_result = subprocess.run([*command, "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert help_result.returncode == 0
    assert "--overwrite" in help_result.stdout


@pytest.mark.parametrize(
    "conflict", ["README.md", "components/staging.py", "build.py", "metadata.json"]
)
def test_staging_init_preserves_existing_files_before_writing(tmp_path, capsys, conflict):
    existing = tmp_path / conflict
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("Keep my changes")
    assert main(["init", str(tmp_path), "--include-staging"]) == 1
    assert "Refusing to replace" in capsys.readouterr().err
    assert existing.read_text() == "Keep my changes"
    assert not (tmp_path / "selectjoin.toml").exists()


def test_staging_init_preflights_parent_conflicts(tmp_path, capsys):
    (tmp_path / "components").write_text("Keep this file")
    assert main(["init", str(tmp_path), "--include-staging"]) == 1
    assert "non-directory parent" in capsys.readouterr().err
    assert (tmp_path / "components").read_text() == "Keep this file"
    assert not (tmp_path / "selectjoin.toml").exists()


@pytest.mark.parametrize("template", ["layers", "shop", "incremental"])
def test_staging_flag_rejects_other_templates_before_writing(tmp_path, capsys, template):
    root = tmp_path / "project"
    assert main(["init", str(root), "--include-staging", "--template", template]) == 1
    assert "applies to the minimal starter" in capsys.readouterr().err
    assert not root.exists()


def test_check_json_reports_success_and_located_errors(tmp_path, capsys):
    root = init_project(tmp_path / "shop", template="shop")
    assert main(["check", "--json", "--project", str(root)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "ok": True,
        "dialect": "duckdb",
        "units": 5,
        "checks": 0,
    }

    model = root / "models" / "completed_orders.py"
    _edit(model, 'source("orders")', 'source("ordrs")')
    assert main(["check", "--json", "--project", str(root)]) == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert result["error"]["file"] == "models/completed_orders.py"
    assert "ordrs" in result["error"]["message"]
    assert captured.err == ""


def test_diagnostic_extracts_file_line_and_suggestion():
    from selectjoin.agents import diagnostic

    assert diagnostic("models/marts/a.py:13 (a): Unknown column: x Did you mean 'y'?") == {
        "message": "models/marts/a.py:13 (a): Unknown column: x Did you mean 'y'?",
        "file": "models/marts/a.py",
        "line": 13,
        "suggestion": "y",
    }
    assert diagnostic("Choose one model/source name, --all, or --layer.") == {
        "message": "Choose one model/source name, --all, or --layer.",
        "file": None,
        "line": None,
        "suggestion": None,
    }


def test_agents_prints_guide_and_writes_agents_file_once(tmp_path, capsys):
    root = init_project(tmp_path / "shop", template="shop")
    assert main(["agents"]) == 0
    guide = capsys.readouterr().out
    assert "selectjoin check --json" in guide
    assert main(["agents", "--write", "--project", str(root)]) == 0
    assert (root / "AGENTS.md").read_text() == guide
    capsys.readouterr()
    assert main(["agents", "--write", "--project", str(root)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert main(["agents", "--write", "--force", "--project", str(root)]) == 0


def test_skills_list_and_install_into_the_project(tmp_path, capsys):
    from selectjoin.agents import skills

    bundled = skills()
    assert [skill.name for skill in bundled] == [
        "selectjoin-add-model",
        "selectjoin-change-model",
        "selectjoin-reuse-logic",
        "selectjoin-trace-column",
    ]
    for skill in bundled:
        assert skill.text.startswith(f"---\nname: {skill.name}\ndescription: ")
        assert "Use when" in skill.description and "selectjoin " in skill.text

    assert main(["skills", "--json"]) == 0
    assert [row["name"] for row in json.loads(capsys.readouterr().out)] == [
        skill.name for skill in bundled
    ]

    root = init_project(tmp_path / "shop", template="shop")
    assert main(["skills", "--write", "--project", str(root)]) == 0
    installed = root / ".claude" / "skills" / "selectjoin-add-model" / "SKILL.md"
    assert installed.read_text() == bundled[0].text
    capsys.readouterr()
    assert main(["skills", "--write", "--project", str(root)]) == 1
    assert "already exist" in capsys.readouterr().err
    assert main(["skills", "--write", "--force", "--project", str(root)]) == 0
    assert main(["skills", "--write", "--dir", "/tmp/x", "--project", str(root)]) == 1
    assert main(["skills", "--write", "--dir", "agents", "--project", str(root)]) == 0
    assert (root / "agents" / "selectjoin-trace-column" / "SKILL.md").is_file()
    # Installing skills does not disturb the project.
    assert main(["check", "--project", str(root)]) == 0


def _edit(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def test_errors_name_one_location_and_suggest_the_nearest_name(tmp_path, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    customers = root / "models" / "staging" / "stg_customers.py"
    _edit(customers, "normalized.customer_name.asc()", "normalized.customer_nam.asc()")

    # The typo is three models upstream of the mart, but only its own file is named.
    assert main(["check", "--project", str(root)]) == 1
    message = capsys.readouterr().err.strip()
    assert message.startswith("Error: models/staging/stg_customers.py:")
    assert message.count(".py") == 1 and "Line:" not in message
    # The intended name is an alias the model defines, not an upstream column.
    assert message.endswith("Did you mean 'customer_name'?")

    assert main(["check", "--json", "--project", str(root)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["error"]["file"] == "models/staging/stg_customers.py"
    assert isinstance(report["error"]["line"], int)
    assert report["error"]["suggestion"] == "customer_name"
    assert report["errors"] == [report["error"]]


def test_check_reports_every_independent_problem_in_one_run(tmp_path, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    staging = root / "models" / "staging"
    _edit(staging / "stg_customers.py", "normalized.customer_name.asc()", "normalized.nope.asc()")
    _edit(staging / "stg_archived_orders.py", 'grain="order_id"', 'grain="order_idd"')

    assert main(["check", "--project", str(root)]) == 1
    message = capsys.readouterr().err
    assert message.startswith("Error: 2 problems found.\n  1. ")
    assert "stg_archived_orders.py" in message and "stg_customers.py" in message
    # Models downstream of a broken one repeat its error, which is reported once.
    assert message.count("\n  ") == 2

    assert main(["check", "--json", "--project", str(root)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert sorted(error["file"] for error in report["errors"]) == [
        "models/staging/stg_archived_orders.py",
        "models/staging/stg_customers.py",
    ]
    assert report["error"] == report["errors"][0]


def test_unknown_names_and_unreadable_files_are_explained(tmp_path, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    mart = root / "models" / "marts" / "mart_customer_revenue.py"
    assert main(["compile", "mart_customer_revenu", "--project", str(root)]) == 1
    assert "Did you mean 'mart_customer_revenue'?" in capsys.readouterr().err
    assert main(["compile", "zzz", "--project", str(root)]) == 1
    assert "Use 'selectjoin list'." in capsys.readouterr().err

    _edit(mart, '"int_order_customer_features"', '"int_order_customer_feature"')
    assert main(["check", "--json", "--project", str(root)]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["file"] == "models/marts/mart_customer_revenue.py"
    assert error["suggestion"] == "int_order_customer_features"
    _edit(mart, '"int_order_customer_feature"', '"int_order_customer_features"')

    # Two files that cannot be imported are both reported, with the syntax error's line.
    orders = root / "models" / "staging" / "stg_orders.py"
    orders.write_text(orders.read_text() + "\ndef broken(:\n")
    mart.write_text(mart.read_text() + "\nimport no_such_module\n")
    assert main(["check", "--project", str(root)]) == 1
    message = capsys.readouterr().err
    assert "2 problems found." in message
    assert "No module named 'no_such_module'" in message
    assert "stg_orders.py:" in message and "Python syntax error" in message


def test_bare_command_and_help_show_grouped_commands(capsys):
    from selectjoin.cli import GROUPS, parser

    assert main([]) == 0
    overview = capsys.readouterr().out
    assert overview.startswith("usage: selectjoin COMMAND [options]")
    assert "Start:\n  init            Create a runnable example project" in overview
    assert "New here? Run: selectjoin init my_project" in overview
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    assert stop.value.code == 0 and capsys.readouterr().out == overview

    # Every command is listed exactly once, so a new one cannot be left out of the help.
    grouped = [name for _, names in GROUPS for name in names]
    registered = parser()._subparsers._group_actions[0].choices
    assert sorted(grouped) == sorted(registered) and len(grouped) == len(set(grouped))

    with pytest.raises(SystemExit) as stop:
        main(["chek"])
    assert stop.value.code == 2
    assert "Unknown command 'chek'. Did you mean 'check'?" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["compile", "--help"])
    assert "Compile a model or source into SQL" in capsys.readouterr().out


def test_inspect_prints_a_readable_table(tmp_path, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    assert main(["inspect", "stg_orders", "--project", str(root)]) == 0
    output = capsys.readouterr().out
    assert output.startswith(
        "stg_orders · staging · view\nFile:       models/staging/stg_orders.py\n"
    )
    assert "Upstream:   orders\nDownstream: int_all_orders\n" in output
    assert "COLUMN           TYPE\norder_id         BIGINT\n" in output
    assert "{" not in output and "DESCRIPTION" not in output

    mart = root / "models" / "marts" / "mart_customer_revenue.py"
    _edit(
        mart,
        '@model(grain="customer_id")',
        '@model(grain="customer_id", column_descriptions={"net_revenue": "After discounts."})',
    )
    assert main(["inspect", "mart_customer_revenue", "--project", str(root)]) == 0
    output = capsys.readouterr().out
    assert "TYPE            DESCRIPTION\n" in output
    assert "net_revenue               DECIMAL(18, 2)  After discounts.\n" in output
    assert all(line == line.rstrip() for line in output.splitlines())


def test_materialize_all_skips_sources(tmp_path, capsys):
    root = init_project(tmp_path / "layers", template="layers")
    output = tmp_path / "target"
    args = ["compile", "--all", "--materialize", "--project", str(root), "--output", str(output)]
    assert main(args) == 0
    written = sorted(path.stem for path in output.glob("*.sql"))
    assert len(written) == 8 and "orders" not in written
    assert (output / "mart_customer_revenue.sql").read_text().startswith("CREATE VIEW")
    # Asking for one source by name is still an error with a reason.
    assert main(["compile", "orders", "--materialize", "--project", str(root)]) == 1
    assert "cannot be materialized" in capsys.readouterr().err
