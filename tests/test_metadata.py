import json

import pytest
from sqlglot import exp, parse_one

from selectjoin import ColumnMetadata, MetadataSnapshot, SelectJoinError, TableMetadata, metadata


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
@pytest.mark.parametrize(
    "factory, outputs",
    [
        (metadata.catalogs, ["catalog_name"]),
        (metadata.schemas, ["catalog_name", "schema_name"]),
        (metadata.tables, ["catalog_name", "schema_name", "table_name", "table_type"]),
        (
            metadata.columns,
            [
                "catalog_name",
                "schema_name",
                "table_name",
                "column_name",
                "data_type",
                "is_nullable",
                "ordinal_position",
            ],
        ),
    ],
)
def test_metadata_queries_are_read_only_and_have_normalized_outputs(dialect, factory, outputs):
    query = factory(dialect=dialect)
    tree = parse_one(query.sql(), read=dialect)
    assert isinstance(tree, exp.Select)
    assert tree.named_selects == outputs
    assert not any(isinstance(node, (exp.DDL, exp.DML)) for node in tree.walk())
    with pytest.raises(SelectJoinError, match="new metadata query"):
        query.limit(5).sql(dialect="postgres" if dialect == "duckdb" else "duckdb")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_filters_are_literals_and_type_queries_preserve_precision(dialect):
    hostile = "orders'; DROP TABLE private.accounts; --"
    query = metadata.columns(
        catalog="catalog.name", schema="O'Reilly", table=hostile, dialect=dialect
    )
    tree = parse_one(query.sql(), read=dialect)
    literals = {literal.this for literal in tree.find_all(exp.Literal)}
    assert {hostile, "O'Reilly", "catalog.name"} <= literals
    assert len(list(tree.find_all(exp.Drop))) == 0
    assert ("FORMAT_TYPE" in query.sql().upper()) == (dialect == "postgres")


def rows(table="orders"):
    return [
        {
            "catalog_name": "warehouse",
            "schema_name": "raw",
            "table_name": table,
            "column_name": name,
            "data_type": dtype,
            "is_nullable": nullable,
            "ordinal_position": index,
        }
        for index, (name, dtype, nullable) in enumerate(
            [
                ("id", "BIGINT", False),
                ("amount", "DECIMAL(18, 2)", True),
                ("label", "VARCHAR(32)", "YES"),
            ],
            1,
        )
    ]


def test_snapshot_round_trip_preserves_types_nullability_order_and_empty_objects(tmp_path):
    snapshot = MetadataSnapshot.from_rows(
        dialect="postgres",
        columns=reversed(rows()),
        tables=[
            {
                "catalog_name": "warehouse",
                "schema_name": "raw",
                "table_name": "orders",
                "table_type": "VIEW",
            },
            {
                "catalog_name": "warehouse",
                "schema_name": "raw",
                "table_name": "empty",
                "table_type": "BASE TABLE",
            },
        ],
        schemas=[{"catalog_name": "warehouse", "schema_name": "unused"}],
        catalogs=[{"catalog_name": "unused_database"}],
    )
    path = snapshot.save(tmp_path / "metadata.json")
    assert MetadataSnapshot.load(path) == snapshot
    assert MetadataSnapshot.from_dict(snapshot.to_dict()) == snapshot
    table = next(item for item in snapshot.tables if item.name == "orders")
    assert table.kind == "VIEW"
    assert [column.name for column in table.columns] == ["id", "amount", "label"]
    assert [column.nullable for column in table.columns] == [False, True, True]
    assert table.column_types["amount"] == "DECIMAL(18, 2)"
    assert "unused_database" in snapshot.catalogs
    before = path.read_bytes()
    with pytest.raises(SelectJoinError, match="Cannot save"):
        MetadataSnapshot("postgres").save(path)
    assert path.read_bytes() == before
    snapshot.save(path, overwrite=True)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.update(version=2),
        lambda value: value.update(version=True),
        lambda value: value.update(password="must not be part of the format"),
        lambda value: value.update(tables="wrong shape"),
        lambda value: value["tables"][0]["columns"][0].update(nullable="YES"),
        lambda value: value["tables"][0]["columns"][0].update(position=0),
        lambda value: value["tables"].append(value["tables"][0]),
    ],
)
def test_malformed_snapshots_are_rejected(change, tmp_path):
    value = MetadataSnapshot.from_rows(dialect="postgres", columns=rows()).to_dict()
    change(value)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(value))
    with pytest.raises(SelectJoinError):
        MetadataSnapshot.load(path)


def test_conflicts_invalid_rows_and_unsupported_dialects_are_rejected():
    with pytest.raises(SelectJoinError, match="Duplicate metadata columns"):
        MetadataSnapshot.from_rows(dialect="postgres", columns=rows() + rows())
    with pytest.raises(SelectJoinError, match="table_name"):
        MetadataSnapshot.from_rows(dialect="duckdb", columns=[{}])
    with pytest.raises(SelectJoinError, match="supports"):
        metadata.schemas(dialect="snowflake")
    with pytest.raises(SelectJoinError, match="non-empty"):
        metadata.tables(schema="")
    with pytest.raises(SelectJoinError, match="true, false"):
        ColumnMetadata("id", "INT", nullable=1)


def test_identifier_names_are_literal_and_generated_logical_names_are_stable():
    table = TableMetadata("order.items", schema='a"b', catalog="warehouse")
    tree = exp.to_table(table.relation_sql("duckdb"), dialect="duckdb")
    assert (tree.catalog, tree.db, tree.name) == ("warehouse", 'a"b', "order.items")
    assert exp.to_table(table.relation_sql("postgres"), dialect="postgres").catalog == ""
    assert (
        table.logical_name
        != TableMetadata("order_items", schema='a"b', catalog="warehouse").logical_name
    )
