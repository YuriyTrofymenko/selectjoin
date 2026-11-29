import json

import pytest

from selectjoin import Project
from selectjoin.api import SelectJoinError
from selectjoin.cli import main
from selectjoin.dbt_export import export_dbt
from selectjoin.starter import init_project


def _node(name, *, columns=None, **overrides):
    return {
        "resource_type": "model",
        "package_name": "analytics",
        "name": name,
        "alias": name,
        "database": "warehouse",
        "schema": "marts",
        "relation_name": f'"warehouse"."marts"."{name}"',
        "description": f"dbt model {name}",
        "config": {"materialized": "table"},
        "columns": {
            column: {"name": column, "data_type": data_type}
            for column, data_type in (columns or {}).items()
        },
        **overrides,
    }


def _dbt_project(tmp_path, nodes, *, catalog=None):
    target = tmp_path / "analytics" / "target"
    target.mkdir(parents=True)
    manifest = {
        "metadata": {"project_name": "analytics"},
        "nodes": {f"model.{node['package_name']}.{node['name']}": node for node in nodes},
    }
    (target / "manifest.json").write_text(json.dumps(manifest))
    if catalog is not None:
        (target / "catalog.json").write_text(json.dumps({"nodes": catalog}))
    return target


def _project(tmp_path, *, catalog=False):
    root = tmp_path / "project"
    (root / "sources").mkdir(parents=True)
    (root / "models").mkdir()
    extra = 'catalog = "../analytics/target/catalog.json"\n' if catalog else ""
    (root / "selectjoin.toml").write_text(
        'dialect = "duckdb"\n\n[packages.analytics]\ntype = "dbt"\n'
        'manifest = "../analytics/target/manifest.json"\n' + extra
    )
    (root / "models" / "customer_names.py").write_text(
        "from selectjoin import model, ref, select\n\n\n"
        '@model(grain="customer_id")\n'
        "def build():\n"
        '    customers = ref("analytics.dim_customers")\n'
        "    return select(customers.customer_id, customers.name).from_(customers)\n"
    )
    return root


def test_dbt_package_models_become_typed_sources(tmp_path):
    _dbt_project(
        tmp_path,
        [
            _node("dim_customers", columns={"customer_id": "BIGINT", "name": "TEXT"}),
            _node("helper", config={"materialized": "ephemeral"}),
            _node("installed", package_name="dbt_utils"),
            {"resource_type": "test", "package_name": "analytics", "name": "a_test"},
        ],
    )
    project = Project.load(_project(tmp_path))
    assert sorted(project.units) == ["analytics.dim_customers", "customer_names"]
    unit = project.units["analytics.dim_customers"]
    assert (unit.kind, unit.layer, unit.description) == (
        "source",
        "source",
        "dbt model dim_customers",
    )
    assert dict(unit.columns) == {"customer_id": "BIGINT", "name": "TEXT"}
    assert 'FROM "warehouse"."marts"."dim_customers"' in project.compile("customer_names")
    assert project.inspect("analytics.dim_customers")["path"] == "selectjoin.toml"


def test_dbt_package_columns_are_validated_offline(tmp_path):
    _dbt_project(tmp_path, [_node("dim_customers", columns={"customer_id": "BIGINT"})])
    with pytest.raises(SelectJoinError, match="name"):
        Project.load(_project(tmp_path))


def test_dbt_catalog_supplies_types_the_manifest_lacks(tmp_path):
    node = _node("dim_customers", columns={"customer_id": None})
    catalog = {
        "model.analytics.dim_customers": {
            "columns": {
                "name": {"name": "name", "type": "VARCHAR", "index": 2},
                "customer_id": {"name": "customer_id", "type": "BIGINT", "index": 1},
            }
        }
    }
    _dbt_project(tmp_path, [node], catalog=catalog)
    project = Project.load(_project(tmp_path, catalog=True))
    assert list(project.units["analytics.dim_customers"].columns) == ["customer_id", "name"]


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ('type = "other"\n', "needs type"),
        ('type = "dbt"\n', "needs manifest"),
        ('type = "dbt"\nmanifest = "missing.json"\n', "not found"),
        ('type = "dbt"\nmanifest = "m.json"\nextra = 1\n', "accepts type, manifest, and catalog"),
    ],
)
def test_package_configuration_errors_are_actionable(tmp_path, settings, message):
    root = init_project(tmp_path / "shop", template="shop")
    (root / "m.json").write_text("{}")
    config = root / "selectjoin.toml"
    config.write_text(config.read_text() + "\n[packages.analytics]\n" + settings)
    with pytest.raises(SelectJoinError, match=message):
        Project.load(root)


def test_export_dbt_writes_refs_sources_and_schema(tmp_path):
    files = {
        path.as_posix(): content
        for path, content in export_dbt(
            Project.load(init_project(tmp_path / "layers", template="layers"))
        ).items()
    }
    orders = files["models/selectjoin/sources/orders.sql"]
    assert orders.startswith("{{ config(materialized='ephemeral') }}")
    assert "FROM {{ source('raw', 'orders') }} AS \"orders\"" in orders
    staging = files["models/selectjoin/staging/stg_orders.sql"]
    assert staging.startswith("{{ config(materialized='view') }}")
    assert "FROM {{ ref('orders') }} AS \"orders\"" in staging
    assert "__sj_dbt_" not in "".join(files.values())
    mart = files["models/selectjoin/marts/mart_customer_revenue.sql"]
    assert "{{ ref('int_order_customer_features') }}" in mart
    schema = files["models/selectjoin/_selectjoin__models.yml"]
    assert '  - name: stg_orders\n    columns:\n      - name: "order_id"\n' in schema
    assert '        data_type: "BIGINT"\n        data_tests: [unique, not_null]' in schema
    assert files["models/selectjoin/_selectjoin__sources.yml"].count("      - name:") == 3


def test_export_dbt_refers_to_package_models_in_their_own_project(tmp_path):
    _dbt_project(
        tmp_path, [_node("dim_customers", columns={"customer_id": "BIGINT", "name": "TEXT"})]
    )
    files = export_dbt(Project.load(_project(tmp_path)))
    assert [path.name for path in files] == ["customer_names.sql", "_selectjoin__models.yml"]
    sql = next(iter(files.values()))
    assert "FROM {{ ref('analytics', 'dim_customers') }} AS \"analytics.dim_customers\"" in sql


def test_export_dbt_cli_marks_incremental_models_and_protects_files(tmp_path, capsys):
    root = init_project(tmp_path / "events", template="incremental")
    output = tmp_path / "dbt"
    assert main(["export", "dbt", "--project", str(root), "--output", str(output)]) == 0
    assert "Exported 4 files" in capsys.readouterr().out
    model = (output / "models/selectjoin/staging/stg_events.sql").read_text()
    assert "materialized='incremental'" in model
    assert 'unique_key=["event_id", "occurred_at"]' in model
    assert "alias='events'" in model
    assert "date windows are not exported" in model
    assert "is_incremental" not in model.split("\n\n", 1)[1]
    assert main(["export", "dbt", "--project", str(root), "--output", str(output)]) == 1
    assert "already exist" in capsys.readouterr().err
    assert main(["export", "dbt", "--project", str(root), "--output", str(output), "--force"]) == 0


def _described_project(tmp_path):
    root = init_project(tmp_path / "layers", template="layers")
    mart = root / "models" / "marts" / "mart_customer_revenue.py"
    mart.write_text(
        mart.read_text().replace(
            '@model(layer="marts", grain="customer_id")',
            '@model(layer="marts", grain="customer_id", description="Revenue per customer.", '
            'column_descriptions={"net_revenue": "Revenue after \\"order\\" discounts."})',
        )
    )
    return root


def test_column_descriptions_reach_inspect_and_dbt_and_must_name_real_columns(tmp_path):
    root = _described_project(tmp_path)
    project = Project.load(root)
    described = {"net_revenue": 'Revenue after "order" discounts.'}
    assert project.inspect("mart_customer_revenue")["column_descriptions"] == described
    assert project.inspect("stg_orders")["column_descriptions"] == {}
    schema = export_dbt(project)[
        next(path for path in export_dbt(project) if path.name == "_selectjoin__models.yml")
    ]
    assert '        description: "Revenue after \\"order\\" discounts."' in schema

    mart = root / "models" / "marts" / "mart_customer_revenue.py"
    mart.write_text(mart.read_text().replace('{"net_revenue":', '{"net_revenu":'))
    with pytest.raises(SelectJoinError, match="not an output column. Did you mean 'net_revenue'"):
        Project.load(root)
    with pytest.raises(SelectJoinError, match="column_descriptions must map"):
        from selectjoin import model

        model(column_descriptions={"a": ""})


def test_dbt_package_column_docs_are_imported(tmp_path):
    node = _node("dim_customers", columns={"customer_id": "BIGINT", "name": "TEXT"})
    node["columns"]["name"]["description"] = "Display name."
    _dbt_project(tmp_path, [node])
    project = Project.load(_project(tmp_path))
    assert dict(project.units["analytics.dim_customers"].column_descriptions) == {
        "name": "Display name."
    }


def test_export_lookml_writes_typed_views_for_marts(tmp_path, capsys):
    from selectjoin.lookml_export import export_lookml

    project = Project.load(_described_project(tmp_path))
    files = export_lookml(project, schema="analytics")
    assert [path.as_posix() for path in files] == [
        "views/selectjoin/mart_customer_revenue.view.lkml"
    ]
    view = next(iter(files.values()))
    assert "# Revenue per customer.\n" in view
    assert (
        "view: mart_customer_revenue {\n  sql_table_name: analytics.mart_customer_revenue ;;"
        in view
    )
    assert (
        "  dimension: customer_id {\n    primary_key: yes\n    type: number\n"
        "    sql: ${TABLE}.customer_id ;;\n  }" in view
    )
    assert "  dimension: customer_name {\n    type: string\n" in view
    assert '    description: "Revenue after \\"order\\" discounts."\n' in view
    assert view.endswith("  measure: count {\n    type: count\n  }\n}\n")

    staging = export_lookml(project, layer="staging")
    orders = staging[next(path for path in staging if path.name == "stg_orders.view.lkml")]
    assert (
        "  dimension_group: ordered {\n    type: time\n"
        "    timeframes: [raw, time, date, week, month, quarter, year]\n"
        "    sql: ${TABLE}.ordered_at ;;\n  }" in orders
    )
    assert len(export_lookml(project, everything=True)) == 8
    with pytest.raises(SelectJoinError, match="Unknown layer 'gold'"):
        export_lookml(project, layer="gold")


def test_export_lookml_cli_composite_key_and_file_protection(tmp_path, capsys):
    root = init_project(tmp_path / "events", template="incremental")
    output = tmp_path / "looker"
    args = ["export", "lookml", "--project", str(root), "--output", str(output)]
    assert main(args) == 1
    assert "No models with a table to export in layer 'marts'" in capsys.readouterr().err
    assert main([*args, "--all"]) == 0
    assert "Exported 1 LookML views" in capsys.readouterr().out
    view = (output / "views/selectjoin/stg_events.view.lkml").read_text()
    assert "  sql_table_name: analytics.events ;;" in view
    assert (
        "  dimension: primary_key {\n    primary_key: yes\n    hidden: yes\n"
        "    sql: CAST(${TABLE}.event_id AS TEXT) || '|' || CAST(${TABLE}.occurred_at AS TEXT) ;;"
        in view
    )
    assert view.count("primary_key: yes") == 1
    assert main([*args, "--all"]) == 1
    assert "already exist" in capsys.readouterr().err
    assert main([*args, "--all", "--force"]) == 0
