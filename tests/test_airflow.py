import ast

import pytest

from selectjoin import Project
from selectjoin.airflow_export import export_airflow, stacked_query
from selectjoin.api import SelectJoinError
from selectjoin.cli import main
from selectjoin.starter import init_project


def _layers(tmp_path):
    return Project.load(init_project(tmp_path / "layers", template="layers"))


def _constants(source):
    """Read MODELS and UPSTREAM from the generated DAG without importing Airflow."""
    values = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and node.targets[0].id in ("MODELS", "UPSTREAM"):
            values[node.targets[0].id] = ast.literal_eval(node.value)
    return values


def test_stacked_query_reads_built_models_and_inlines_sources(tmp_path):
    project = _layers(tmp_path)
    query, upstream = stacked_query(project, "stg_orders", dialect="duckdb")
    sql = query.sql(dialect="duckdb", pretty=True)
    assert upstream == []
    assert 'WITH "orders" AS (' in sql and "FROM raw.orders" in sql

    query, upstream = stacked_query(project, "int_all_orders", dialect="duckdb", schema="analytics")
    sql = query.sql(dialect="duckdb", pretty=True)
    assert upstream == ["stg_archived_orders", "stg_orders"]
    assert 'FROM analytics.stg_orders AS "stg_orders"' in sql
    assert 'FROM analytics.stg_archived_orders AS "stg_archived_orders"' in sql
    assert "raw.orders" not in sql


def test_export_airflow_writes_one_task_per_built_model(tmp_path):
    files = {
        path.as_posix(): text
        for path, text in export_airflow(
            _layers(tmp_path), schema="analytics", schedule="@daily", conn_id="duck"
        ).items()
    }
    dag = files["selectjoin.py"]
    constants = _constants(dag)
    assert len(constants["MODELS"]) == 8 and "orders" not in constants["MODELS"]
    assert constants["UPSTREAM"]["int_all_orders"] == ["stg_archived_orders", "stg_orders"]
    assert constants["UPSTREAM"]["mart_customer_revenue"] == ["int_order_customer_features"]
    assert "stg_orders" not in constants["UPSTREAM"]
    # Every task's parents come earlier, so the list is a valid run order.
    for name, parents in constants["UPSTREAM"].items():
        assert all(
            constants["MODELS"].index(parent) < constants["MODELS"].index(name)
            for parent in parents
        )
    assert "dag_id='selectjoin'" in dag and "schedule='@daily'" in dag and "conn_id='duck'" in dag
    mart = files["selectjoin_sql/mart_customer_revenue.sql"]
    assert "CREATE OR REPLACE VIEW analytics.mart_customer_revenue AS" in mart
    assert 'FROM analytics.int_order_customer_features AS "int_order_customer_features"' in mart
    assert mart.rstrip().endswith(";")
    assert sorted(files) == sorted(
        ["selectjoin.py", *[f"selectjoin_sql/{name}.sql" for name in constants["MODELS"]]]
    )


def test_export_airflow_cli_rebuilds_incremental_tables_and_protects_files(tmp_path, capsys):
    root = init_project(tmp_path / "events", template="incremental")
    output = tmp_path / "dags"
    args = ["export", "airflow", "--project", str(root), "--output", str(output)]
    assert main([*args, "--dag-id", "events"]) == 0
    assert "Exported an Airflow DAG with 1 tasks" in capsys.readouterr().out
    assert "schedule=None" in (output / "events.py").read_text()
    sql = (output / "events_sql" / "stg_events.sql").read_text()
    assert "rebuilds the whole table on every run" in sql
    assert "DROP TABLE IF EXISTS analytics.events;\nCREATE TABLE analytics.events AS" in sql
    assert main([*args, "--dag-id", "events"]) == 1
    assert "already exist" in capsys.readouterr().err
    assert main([*args, "--dag-id", "events", "--force"]) == 0
    assert main([*args, "--dag-id", "bad id"]) == 1
    assert "--dag-id may contain" in capsys.readouterr().err


def test_export_airflow_rejects_projects_without_built_models(tmp_path):
    root = tmp_path / "only_sources"
    (root / "sources").mkdir(parents=True)
    (root / "models").mkdir()
    (root / "selectjoin.toml").write_text('dialect = "duckdb"\n')
    (root / "sources" / "orders.py").write_text(
        "from selectjoin import select, source, table\n\n\n@source\ndef build():\n"
        '    raw = table("raw.orders", schema={"order_id": "BIGINT"})\n'
        "    return select(raw.order_id).from_(raw)\n"
    )
    with pytest.raises(SelectJoinError, match="no view or table models"):
        export_airflow(Project.load(root))
