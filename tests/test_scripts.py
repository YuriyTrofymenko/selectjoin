import json

import pytest

from selectjoin import Project
from selectjoin.api import SelectJoinError
from selectjoin.cli import main
from selectjoin.scripts import run, scripts
from selectjoin.starter import init_project


def _script(root, name, body):
    path = root / "scripts" / f"{name}.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def test_scripts_are_listed_without_being_run(tmp_path, capsys):
    root = init_project(tmp_path / "project", include_staging=True)
    assert main(["scripts", "--project", str(root)]) == 0
    assert "No scripts yet" in capsys.readouterr().out

    marker = tmp_path / "ran"
    _script(
        root,
        "report",
        '"""Count the models."""\n'
        f"open({str(marker)!r}, 'w').close()\n\n"
        "def run(project, layer: str = '', limit: int = 5, *, dry_run: bool = False):\n"
        "    return None\n",
    )
    _script(root, "_private", "def run(project):\n    pass\n")
    _script(root, "nested/audit", "def run(project, since):\n    '''Audit one period.'''\n")

    found = {script.name: script for script in scripts(root)}
    assert sorted(found) == ["nested.audit", "report"]
    assert found["report"].description == "Count the models."
    assert [item.flag for item in found["report"].parameters] == ["--layer", "--limit", "--dry-run"]
    assert found["nested.audit"].parameters[0].required
    assert found["nested.audit"].usage() == "selectjoin run nested.audit --since SINCE"
    assert not marker.exists()

    assert main(["scripts", "--json", "--project", str(root)]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[1]["parameters"][1] == {
        "name": "limit",
        "option": "--limit",
        "type": "int",
        "default": "5",
        "required": False,
    }
    assert not marker.exists()


def test_run_passes_typed_options_and_project_imports_work(tmp_path, capsys):
    root = init_project(tmp_path / "project", template="layers")
    _script(
        root,
        "show",
        "from ..components.orders import normalize_status\n\n\n"
        "def run(project, layer: str, limit: int = 2, names: list[str] = (), *,\n"
        "        loud: bool = False):\n"
        "    assert callable(normalize_status)\n"
        "    models = [model.name for model in project.models(layer=layer)][:limit]\n"
        "    print(type(limit).__name__, loud, list(names), models)\n",
    )
    command = ["run", "--project", str(root), "show"]
    assert main([*command, "--layer", "marts", "--limit", "1", "--loud", "--names", "a", "b"]) == 0
    assert capsys.readouterr().out.strip() == "int True ['a', 'b'] ['mart_customer_revenue']"

    with pytest.raises(SystemExit) as stopped:
        main([*command])  # --layer is required
    assert stopped.value.code == 2
    assert "--layer" in capsys.readouterr().err

    project = Project.load(root)
    assert run(project, "show", ["--layer", "staging"]) is None
    assert "stg_" in capsys.readouterr().out


def test_run_reports_exit_codes_unknown_names_and_script_errors(tmp_path, capsys):
    root = init_project(tmp_path / "project", include_staging=True)
    assert main(["run", "--project", str(root), "anything"]) == 1
    assert "no scripts/ folder yet" in capsys.readouterr().err

    _script(
        root,
        "gate",
        "def run(project, **options):\n    print(sorted(options.items()))\n    return 3\n",
    )
    _script(root, "broken", "def run(project):\n    values = {}\n    return values['missing']\n")
    _script(root, "empty", "VALUE = 1\n")

    assert main(["run", "--project", str(root), "gate", "--since", "2026-01-01", "--dry-run"]) == 3
    assert capsys.readouterr().out.strip() == "[('dry_run', True), ('since', '2026-01-01')]"

    assert main(["run", "--project", str(root), "gat"]) == 1
    assert "Did you mean 'gate'?" in capsys.readouterr().err

    assert main(["run", "--project", str(root), "broken"]) == 1
    error = capsys.readouterr().err
    assert "scripts/broken.py:3" in error and "KeyError" in error

    assert main(["run", "--project", str(root), "empty"]) == 1
    assert "Define a run(project) function" in capsys.readouterr().err

    with pytest.raises(SelectJoinError, match="Unknown script"):
        run(Project.load(root), "nope")


def test_new_script_and_the_starter_example_run(tmp_path, capsys):
    root = init_project(tmp_path / "project", template="layers")
    assert main(["run", "--project", str(root), "data_dictionary", "--layer", "marts"]) == 0
    assert "Wrote target/data_dictionary.md: 1 models" in capsys.readouterr().out
    text = (root / "target" / "data_dictionary.md").read_text()
    assert "## mart_customer_revenue" in text and "| customer_id | BIGINT |" in text

    assert main(["scripts", "--new", "audits.nulls", "--project", str(root)]) == 0
    assert (root / "scripts" / "audits" / "nulls.py").is_file()
    capsys.readouterr()
    assert main(["scripts", "--new", "audits.nulls", "--project", str(root)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert main(["scripts", "--new", "../escape", "--project", str(root)]) == 1
    assert main(["run", "--project", str(root), "audits.nulls", "--limit", "1"]) == 0
    # Scripts live beside the project without changing it.
    assert main(["check", "--project", str(root)]) == 0


def test_checks_live_in_the_scripts_folder_and_the_old_location_still_works(tmp_path, capsys):
    root = init_project(tmp_path / "project", template="layers")
    assert (root / "scripts" / "checks.py").is_file() and not (root / "checks.py").exists()
    project = Project.load(root)
    names = [check.name for check in project.checks()]
    assert "stg_orders.freshness" in names

    # It is listed beside the scripts, marked as checks, and is not something to run.
    assert main(["scripts", "--json", "--project", str(root)]) == 0
    rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)}
    assert rows["checks"]["kind"] == "checks" and rows["checks"]["usage"] == "selectjoin checks"
    assert rows["data_dictionary"]["kind"] == "script"
    assert main(["run", "--project", str(root), "checks"]) == 1
    assert "compiled, not run" in capsys.readouterr().err
    assert main(["checks", "--project", str(root)]) == 0
    assert "stg_orders.freshness" in capsys.readouterr().out

    # A project that still keeps checks.py in its root loads the same checks.
    (root / "scripts" / "checks.py").rename(root / "checks.py")
    assert [check.name for check in Project.load(root).checks()] == names

    # Both at once is ambiguous.
    (root / "scripts" / "checks.py").write_text((root / "checks.py").read_text())
    with pytest.raises(SelectJoinError, match="defined twice"):
        Project.load(root).checks()

    # Errors name the file the checks came from.
    (root / "checks.py").unlink()
    (root / "scripts" / "checks.py").write_text("VALUE = 1\n")
    with pytest.raises(SelectJoinError, match=r"scripts/checks\.py: Export a build"):
        Project.load(root).checks()
