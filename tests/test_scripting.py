import sqlite3

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify
from sqlglot.schema import MappingSchema

from selectjoin import (
    ColumnMetadata,
    MetadataSnapshot,
    Project,
    SelectJoinError,
    TableMetadata,
    model,
    ref,
    relation,
    select,
    source,
)
from selectjoin.starter import init_project


def snapshot(dialect="duckdb"):
    return MetadataSnapshot(
        dialect,
        (
            TableMetadata(
                "orders",
                "raw",
                "warehouse",
                (
                    ColumnMetadata("id", "BIGINT", False, 1),
                    ColumnMetadata("status", "VARCHAR", True, 2),
                    ColumnMetadata("amount", "DECIMAL(18, 2)", True, 3),
                    ColumnMetadata("updated_at", "TIMESTAMP", False, 4),
                ),
            ),
            TableMetadata(
                "archived_orders",
                "raw",
                "warehouse",
                (
                    ColumnMetadata("id", "BIGINT", False, 1),
                    ColumnMetadata("status", "VARCHAR", True, 2),
                    ColumnMetadata("amount", "DECIMAL(18, 2)", True, 3),
                    ColumnMetadata("updated_at", "TIMESTAMP", False, 4),
                ),
            ),
        ),
    )


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_snapshot_to_layer_loop_to_downstream_model_is_typed_and_repeatable(tmp_path, dialect):
    path = snapshot(dialect).save(tmp_path / "metadata.json")
    project = Project.from_snapshot(path)

    def clean(rows, *, fallback):
        return (
            rows.normalize_text("status")
            .fill_missing({"status": fallback, "amount": 0})
            .deduplicate(by="id", order_by=["updated_at DESC", "amount DESC", "status ASC"])
        )

    for table in project.sources():
        assert table.columns["amount"] == "DECIMAL(18, 2)"
        project.add_model(
            "clean." + table.name,
            upstream=table,
            template=clean,
            parameters={"fallback": "unknown"},
            layer="staging",
            grain="id",
        )
    project.add_model(
        "summary",
        lambda: (
            ref("clean.warehouse.raw.orders")
            .pipeline()
            .aggregate(revenue=lambda row: row.c.amount.sum())
        ),
        layer="marts",
    )
    output = project.compile_all(output=tmp_path / "sql")
    assert len(output) == 3
    assert (tmp_path / "sql/clean/warehouse/raw/orders.sql").read_text() == output[
        "clean.warehouse.raw.orders"
    ]
    assert project.columns("summary")["revenue"] != "UNKNOWN"
    assert project.compile_all() == output
    tree = parse_one(output["summary"], read=dialect)
    raw = snapshot(dialect).tables[0]
    schemas = MappingSchema(dialect=dialect)
    schemas.add_table(raw.relation_sql(dialect), raw.column_types)
    qualify(tree, dialect=dialect, schema=schemas)
    with pytest.raises(SelectJoinError, match="Refusing to replace"):
        project.compile_all(output=tmp_path / "sql")


def test_forward_references_and_unused_refs_preserve_graph_semantics():
    project = Project()
    project.add_model("first", lambda: source("raw").pipeline().normalize_text("label"))
    project.add_source("raw", "raw.input", schema={"id": "INT", "label": "TEXT"})
    project.add_model(
        "second",
        lambda: ref("first").pipeline().derive(flag=lambda row: row.c.id > 0).drop_columns("label"),
    )
    project.add_model("unused", lambda run: (run.ref("missing"), run.query("raw"))[1])
    assert project.columns("second") == {"id": "INT", "flag": "BOOLEAN"}
    assert project.unit("unused").dependencies == {"raw"}


def test_columns_propagate_through_joins_ctes_casts_and_branches():
    left = relation("left_table", schema={"id": "INT", "amount": "INT"})
    right = relation("right_table", schema={"other_id": "INT", "label": "TEXT"})
    joined = left.join(right, on=lambda a, b: a.id == b.other_id)
    cleaned = (
        joined.drop_columns("other_id")
        .rename_columns({"label": "name"})
        .cast_columns({"amount": "DOUBLE"})
    )
    assert cleaned.schema == {"id": "INT", "amount": "DOUBLE", "name": "TEXT"}
    assert joined.schema == {"id": "INT", "amount": "INT", "other_id": "INT", "label": "TEXT"}
    query = select("*").from_("local").with_("local", as_=left)
    assert query.drop_columns("amount").schema == {"id": "INT"}


@pytest.mark.parametrize("template", [False, True])
def test_cycles_and_missing_references_have_useful_errors(template):
    project = Project()
    if template:
        project.add_model("a", upstream="b", template=lambda rows: rows.drop_columns("unused"))
        project.add_model("b", upstream="a", template=lambda rows: rows.drop_columns("unused"))
    else:
        project.add_model("a", lambda run: run.query("b"))
        project.add_model("b", lambda run: run.query("a"))
    with pytest.raises(SelectJoinError, match="a -> b -> a"):
        project.validate()
    assert project.units == {}
    missing = Project()
    missing.add_model("model", upstream="missing", template=lambda rows: rows)
    with pytest.raises(SelectJoinError, match="references unknown unit 'missing'"):
        missing.compile_all()


def test_failed_validation_preserves_previous_graph_and_output_files(tmp_path):
    project = Project()
    project.add_source("raw", "input", schema={"id": "INT"})
    project.add_model("valid", lambda: ref("raw").pipeline())
    project.compile_all(output=tmp_path / "sql")
    units, analysis = project.units, project._analysis
    before = (tmp_path / "sql/valid.sql").read_bytes()
    project.add_model("bad", lambda: ref("raw").pipeline().drop_columns("missing"))
    with pytest.raises(SelectJoinError, match="unknown output"):
        project.compile_all(output=tmp_path / "sql", overwrite=True)
    assert project.units is units and project._analysis is analysis
    assert (tmp_path / "sql/valid.sql").read_bytes() == before
    assert not (tmp_path / "sql/bad.sql").exists()


def test_duplicate_registration_and_raw_tables_in_models_are_rejected():
    project = Project()
    project.add_source("raw", "input", schema={"id": "INT"})
    with pytest.raises(SelectJoinError, match="Duplicate name"):
        project.add_model("raw", lambda: ref("raw").pipeline())
    project.add_model("bad", relation("private.input", schema={"id": "INT"}))
    with pytest.raises(SelectJoinError, match="raw table"):
        project.validate()
    with pytest.raises(SelectJoinError, match="Unknown layer"):
        Project().add_model("bad", lambda: None, layer="unknown")


def test_explicit_queries_decorated_builders_and_multiple_inputs_work():
    project = Project()
    project.add_source("raw", "input", schema={"id": "INT", "amount": "INT"})
    project.add_model("explicit", project.query("raw").drop_columns("amount"))

    @model(grain="id")
    def copied():
        return ref("explicit").pipeline()

    project.add_model("copied", copied)
    project.add_model("combined", lambda run: run.query("copied").union(run.query("explicit")))
    assert project.columns("combined") == {"id": "INT"}
    assert project.unit("combined").dependencies == {"copied", "explicit"}


def test_file_models_get_propagation_regardless_of_filename_order(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    (root / "models/a_first.py").write_text("""from selectjoin import model, ref
@model(grain="order_id")
def build():
    return ref("z_upstream").pipeline().drop_columns("status")
""")
    (root / "models/z_upstream.py").write_text("""from selectjoin import model, source
@model(grain="order_id")
def build():
    return source("orders").pipeline().normalize_text("status")
""")
    project = Project.load(root)
    assert "status" not in project.columns("a_first")
    assert project.columns("a_first")["order_id"] == "BIGINT"
    # Script definitions can extend a file project using the same compiler.
    project.add_model(
        "scripted", upstream="a_first", template=lambda rows: rows.drop_columns("amount")
    )
    assert "amount" not in project.columns("scripted")


def test_snapshot_scope_and_empty_project_are_explicit():
    multi = MetadataSnapshot(
        "postgres", (TableMetadata("orders", "raw", "one"), TableMetadata("orders", "raw", "two"))
    )
    with pytest.raises(SelectJoinError, match="one database"):
        Project.from_snapshot(multi)
    assert [unit.name for unit in Project.from_snapshot(multi, catalog="one").sources()] == [
        "one.raw.orders"
    ]
    assert Project().compile_all() == {}
    assert Project.from_snapshot(snapshot(), schema="missing").sources() == []


def test_discovered_identifiers_preserve_case_dots_and_quotes():
    table = TableMetadata(
        'Odd"Table',
        "Raw",
        "Warehouse",
        (
            ColumnMetadata("ID", "BIGINT"),
            ColumnMetadata("id", "INT"),
            ColumnMetadata("a.b", "TEXT"),
            ColumnMetadata("custom", "public.my_domain"),
        ),
    )
    snapshot = MetadataSnapshot("postgres", (table,))
    project = Project.from_snapshot(snapshot)
    input_table = project.sources()[0]
    assert input_table.columns == {"ID": "BIGINT", "id": "INT", "a.b": "TEXT", "custom": "UNKNOWN"}
    assert snapshot.tables[0].column_types["custom"] == "public.my_domain"
    project.add_model(
        "clean",
        upstream=input_table,
        template=lambda rows: rows.rename_columns({"ID": "key"}).drop_columns("custom"),
        grain="key",
    )
    assert project.columns("clean") == {"key": "BIGINT", "id": "INT", "a.b": "TEXT"}
    assert '"Raw"."Odd""Table"' in project.compile("clean")
    assert relation('"Raw"."Orders"', schema={"ID": "BIGINT"}, dialect="postgres").schema == {
        "ID": "BIGINT"
    }


def test_batch_preflight_prevents_partial_outputs_on_parent_conflicts(tmp_path):
    project = Project()
    project.add_source("raw", "input", schema={"id": "INT"})
    project.add_model("a", lambda run: run.query("raw"))
    project.add_model("b.child", lambda run: run.query("raw"))
    output = tmp_path / "sql"
    output.mkdir()
    (output / "b").write_text("User-owned file")
    with pytest.raises(SelectJoinError, match="non-directory parent"):
        project.compile_all(output=output)
    assert not (output / "a.sql").exists()
    assert (output / "b").read_text() == "User-owned file"


def test_compiled_script_returns_expected_rows_using_select_only_inline_fixtures():
    project = Project(dialect="postgres")
    project.add_source("raw", "input", schema={"id": "INT", "label": "TEXT", "sequence": "INT"})
    project.add_model(
        "clean",
        upstream="raw",
        template=lambda rows: (
            rows.normalize_text("label")
            .fill_missing({"label": "unknown"})
            .deduplicate(by="id", order_by="sequence DESC")
        ),
    )
    tree = parse_one(project.compile("clean"), read="postgres")
    fixture = parse_one(
        "SELECT 1 AS id, ' OLD ' AS label, 1 AS sequence "
        "UNION ALL SELECT 1, ' NEW ', 2 UNION ALL SELECT 2, ' ', 1"
    )
    ctes = tree.args["with_"].expressions
    tree.args["with_"].set(
        "expressions",
        [exp.CTE(this=fixture, alias=exp.TableAlias(this=exp.to_identifier("input")))] + ctes,
    )
    with sqlite3.connect(":memory:") as connection:
        assert connection.execute(tree.sql(dialect="sqlite")).fetchall() == [
            (1, "new", 2),
            (2, "unknown", 1),
        ]
