"""Snapshot-driven inputs, explicit identities, and project-scoped helper imports."""

import builtins
import json
import sys
from types import ModuleType

import pytest

from selectjoin import (
    ColumnMetadata,
    MetadataSnapshot,
    Project,
    SelectJoinError,
    TableMetadata,
    model,
    snapshot_table,
)
from selectjoin.starter import init_project


def test_snapshot_changes_propagate_without_changing_source_or_model_code(tmp_path):
    root = init_project(tmp_path / "project", include_staging=True)
    source_before = (root / "sources/orders.py").read_bytes()
    model_before = (root / "models/staging/stg_orders.py").read_bytes()
    path = root / "metadata.json"
    value = json.loads(path.read_text())
    value["tables"][0]["columns"].append(
        {"name": "region", "data_type": "VARCHAR", "nullable": True, "position": 6}
    )
    path.write_text(json.dumps(value))
    project = Project.load(root)
    assert list(project.columns("stg_orders"))[-1] == "region"
    assert '"region"' in project.compile("stg_orders")
    assert (root / "sources/orders.py").read_bytes() == source_before
    assert (root / "models/staging/stg_orders.py").read_bytes() == model_before
    value["tables"][0]["columns"] = [
        column for column in value["tables"][0]["columns"] if column["name"] != "status"
    ]
    path.write_text(json.dumps(value))
    with pytest.raises(SelectJoinError, match="status"):
        Project.load(root)


def test_explicit_names_survive_filename_renames_and_nested_helper_imports(tmp_path):
    root = init_project(tmp_path / "project", include_staging=True)
    (root / "sources/orders.py").rename(root / "sources/input_snapshot.py")
    nested = root / "models/staging/deep/nested"
    nested.mkdir(parents=True)
    (root / "models/staging/stg_orders.py").rename(nested / "status_cleaning.py")
    project = Project.load(root)
    assert set(project.units) == {"orders", "stg_orders"}
    assert project.unit("stg_orders").dependencies == {"orders"}
    assert project.unit("stg_orders").path == nested / "status_cleaning.py"
    assert '"normalized_order_status" AS (' in project.compile("stg_orders")


@pytest.mark.parametrize(
    "import_code, call",
    [
        (
            "from components.staging import trim_lowercase_and_nullify_empty_status",
            "trim_lowercase_and_nullify_empty_status",
        ),
        ("from components import staging", "staging.trim_lowercase_and_nullify_empty_status"),
        ("import components.staging", "components.staging.trim_lowercase_and_nullify_empty_status"),
        ("import components.staging as staging", "staging.trim_lowercase_and_nullify_empty_status"),
    ],
)
def test_absolute_helper_imports_are_isolated_reload_and_preserve_global_modules(
    tmp_path, monkeypatch, import_code, call
):
    global_components = ModuleType("components")
    global_components.__path__ = []
    global_helper = ModuleType("components.staging")
    monkeypatch.setitem(sys.modules, "components", global_components)
    monkeypatch.setitem(sys.modules, "components.staging", global_helper)
    original_import = builtins.__import__
    first = init_project(tmp_path / "first", include_staging=True)
    second = init_project(tmp_path / "second", include_staging=True)
    for root in (first, second):
        path = root / "models/staging/stg_orders.py"
        value = (
            path.read_text()
            .replace(
                "from components.staging import trim_lowercase_and_nullify_empty_status",
                import_code,
            )
            .replace(
                "return trim_lowercase_and_nullify_empty_status(orders)", f"return {call}(orders)"
            )
        )
        path.write_text(value)
    helper = first / "components/staging.py"
    helper.write_text(helper.read_text().replace(".lowercase_text(", ".uppercase_text("))
    assert "UPPER" in Project.load(first).compile("stg_orders")
    assert "LOWER" in Project.load(second).compile("stg_orders")
    helper.write_text(helper.read_text().replace('        .uppercase_text("status")\n', ""))
    compiled = Project.load(first).compile("stg_orders")
    assert "UPPER" not in compiled and "LOWER" not in compiled
    assert sys.modules["components"] is global_components
    assert sys.modules["components.staging"] is global_helper
    assert builtins.__import__ is original_import
    assert not any(name.startswith("_selectjoin_project_") for name in sys.modules)


def test_helper_imports_from_helpers_and_failed_import_cleanup(tmp_path):
    root = init_project(tmp_path / "project", include_staging=True)
    (root / "components/case.py").write_text(
        'def uppercase_status(rows):\n    return rows.uppercase_text("status")\n'
    )
    helper = root / "components/staging.py"
    helper.write_text(
        "from components.case import uppercase_status\n"
        + helper.read_text().replace('.lowercase_text("status")', ".apply(uppercase_status)")
    )
    assert "UPPER" in Project.load(root).compile("stg_orders")
    helper.write_text("from components.missing import CASE\n")
    with pytest.raises(SelectJoinError, match="components.missing"):
        Project.load(root)
    assert not any(name.startswith("_selectjoin_project_") for name in sys.modules)


@pytest.mark.parametrize("problem", ["missing", "malformed", "dialect", "empty", "absent"])
def test_snapshot_failures_are_actionable_and_do_not_write_sql(tmp_path, problem):
    root = init_project(tmp_path / "project", include_staging=True)
    path = root / "metadata.json"
    value = json.loads(path.read_text())
    if problem == "missing":
        path.unlink()
        error = "Cannot load"
    elif problem == "malformed":
        path.write_text("{ invalid JSON")
        error = "Cannot load"
    else:
        if problem == "dialect":
            value["dialect"] = "postgres"
            error = "does not match"
        elif problem == "empty":
            value["tables"][0]["columns"] = []
            error = "has no columns"
        else:
            value["tables"] = []
            error = "not present"
        path.write_text(json.dumps(value))
    with pytest.raises(SelectJoinError, match=error):
        Project.load(root)
    assert not (root / "target").exists()


def test_snapshot_lookup_qualifies_ambiguous_and_unusual_identifiers():
    snapshot = MetadataSnapshot(
        "duckdb",
        (
            TableMetadata("orders", schema="raw", catalog="one"),
            TableMetadata("orders", schema="raw", catalog="two"),
            TableMetadata("odd.name", schema='a"b', columns=(ColumnMetadata("ID", "INT"),)),
        ),
    )
    with pytest.raises(SelectJoinError, match="ambiguous"):
        snapshot.table("raw.orders")
    assert snapshot.table("one.raw.orders").catalog == "one"
    assert snapshot.table('"a""b"."odd.name"').column_types == {"ID": "INT"}
    with pytest.raises(SelectJoinError, match="not present"):
        snapshot.table("missing")


def test_postgres_snapshot_source_preserves_literal_column_and_table_names(tmp_path):
    root = init_project(tmp_path / "project")
    (root / "selectjoin.toml").write_text('dialect = "postgres"\n')
    snapshot = MetadataSnapshot(
        "postgres",
        (
            TableMetadata(
                "odd.name",
                schema='a"b',
                columns=(
                    ColumnMetadata("ID", "INT"),
                    ColumnMetadata("odd.field", "TEXT"),
                ),
            ),
        ),
    )
    snapshot.save(root / "metadata.json", overwrite=True)
    (root / "sources/orders.py").write_text("""from selectjoin import source, snapshot_table

@source(name="odd")
def build():
    return snapshot_table('"a""b"."odd.name"')
""")
    project = Project.load(root)
    assert project.columns("odd") == {"ID": "INT", "odd.field": "TEXT"}
    assert 'FROM "a""b"."odd.name"' in project.compile("odd")
    assert MetadataSnapshot.load(root / "metadata.json") == snapshot


def test_explicit_names_reject_duplicates_invalid_names_and_registration_conflicts(tmp_path):
    root = init_project(tmp_path / "project", include_staging=True)
    original = root / "models/staging/stg_orders.py"
    (original.parent / "other_file.py").write_text(original.read_text())
    with pytest.raises(SelectJoinError, match="Duplicate name 'stg_orders'"):
        Project.load(root)
    for name in ("", "bad name", "a..b", 42):
        with pytest.raises(SelectJoinError, match="Declared names"):
            model(name=name)
    definition = model(lambda: None, name="declared")
    with pytest.raises(SelectJoinError, match="conflicts"):
        Project().add_model("different", definition)
    with pytest.raises(SelectJoinError, match="inside build"):
        snapshot_table("raw.orders")
