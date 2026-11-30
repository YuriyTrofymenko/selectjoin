import json
import threading
import urllib.error
import urllib.request

import pytest

from selectjoin import Project
from selectjoin.airflow_export import export_airflow
from selectjoin.api import SelectJoinError
from selectjoin.cli import main
from selectjoin.dbt_export import export_dbt
from selectjoin.server import create_server
from selectjoin.starter import init_project


def _model(root, name, body, *, description=None):
    options = f"description={description!r}" if description else ""
    (root / "models" / "staging" / f"{name}.py").write_text(
        "from selectjoin import functions as fn\n"
        "from selectjoin import model, ref, select\n\n\n"
        f"@model({options})\n"
        "def build():\n"
        '    orders = ref("stg_orders")\n'
        f"    return select(orders.order_id, {body}).from_(orders)\n"
    )


def test_serve_answers_only_requests_addressed_to_this_machine(tmp_path):
    root = init_project(tmp_path / "project")
    with create_server(root, port=0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/api/project"
        try:
            with urllib.request.urlopen(url) as response:
                assert "units" in json.load(response) or response.status == 200
            for host in ("attacker.example", f"attacker.example:{server.server_port}"):
                request = urllib.request.Request(url, headers={"Host": host})
                with pytest.raises(urllib.error.HTTPError) as refused:
                    urllib.request.urlopen(request)
                assert refused.value.code == 403
            local = urllib.request.Request(url, headers={"Host": "localhost:1"})
            with urllib.request.urlopen(local) as response:
                assert response.status == 200
        finally:
            server.shutdown()


def test_exports_refuse_text_the_target_would_run_as_a_template(tmp_path):
    root = init_project(tmp_path / "project", include_staging=True)
    _model(root, "stg_flagged", "fn.lit(\"{{ env_var('TOKEN') }}\").as_(\"note\")")
    with pytest.raises(SelectJoinError, match="dbt would run as a template"):
        export_dbt(Project.load(root))

    _model(root, "stg_flagged", 'fn.lit("fine").as_("note")', description="See {% if x %}")
    with pytest.raises(SelectJoinError, match="its description contains"):
        export_dbt(Project.load(root))

    _model(root, "stg_flagged", 'fn.lit("{% endraw %}").as_("note")')
    with pytest.raises(SelectJoinError, match="to Airflow"):
        export_airflow(Project.load(root))

    # Ordinary braces are still fine everywhere.
    _model(root, "stg_flagged", 'fn.lit("{a}").as_("note")', description="Plain text.")
    assert export_dbt(Project.load(root))
    assert export_airflow(Project.load(root))


def test_layer_descriptions_stay_on_one_line(tmp_path, capsys):
    root = init_project(tmp_path / "project", template="layers")
    config = root / "selectjoin.toml"
    config.write_text(
        config.read_text()
        + '\n[layers.reporting]\npath = "models/reporting"\nprefix = "rpt_"\n'
        + 'description = "first\\nimport os"\n'
    )
    assert main(["check", "--project", str(root)]) == 1
    assert "must be a single line" in capsys.readouterr().err


def test_skills_cannot_be_written_outside_the_project(tmp_path, capsys):
    root = init_project(tmp_path / "project")
    assert main(["skills", "--write", "--dir", "../outside", "--project", str(root)]) == 1
    assert "inside the project" in capsys.readouterr().err
    assert not (tmp_path / "outside").exists()
