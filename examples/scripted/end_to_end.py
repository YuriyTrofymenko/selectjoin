"""Discover inputs, save metadata, build four layers, and generate SQL only."""

import argparse
import os
from pathlib import Path

from selectjoin import MetadataSnapshot, Project, SelectJoinError, metadata

ORDERING = ["updated_at DESC", "amount DESC", "status ASC"]


def discover(fetch, *, schema="raw"):
    """fetch(query) returns mapping rows; SelectJoin itself never opens a connection."""
    queries = {
        "catalogs": metadata.catalogs(dialect="postgres"),
        "schemas": metadata.schemas(dialect="postgres"),
        "tables": metadata.tables(schema=schema, dialect="postgres"),
        "columns": metadata.columns(schema=schema, dialect="postgres"),
    }
    return MetadataSnapshot.from_rows(
        dialect="postgres", **{kind: fetch(query) for kind, query in queries.items()}
    )


def clean_orders(rows, *, missing_status="unknown"):
    """Shared recipe for current and archived orders."""
    return (
        rows.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .replace_nulls({"status": missing_status, "amount": 0})
        .keep_first_row_per_key(by="order_id", order_by=ORDERING)
    )


def combine_orders(run):
    """Reconcile overlapping inputs after each has been cleaned."""
    return (
        run.query("stg.orders")
        .union(run.query("stg.archived_orders"), distinct=False)
        .keep_first_row_per_key(by="order_id", order_by=ORDERING)
    )


def flag_high_value(rows, *, threshold):
    return rows.derive(is_high_value=lambda row: row.c.amount >= threshold)


def summarize_orders(rows):
    return rows.aggregate(
        by=("status", "is_high_value"),
        order_count=lambda row: row.c.order_id.count(),
        revenue=lambda row: row.c.amount.sum(),
    )


def build_models(snapshot, *, schema="raw", threshold=100):
    # This example deliberately models these two order-shaped inputs, not every
    # table returned by discovery. Different objects can use different recipes.
    selected = tuple(
        table
        for table in snapshot.tables
        if table.schema == schema and table.name in {"orders", "archived_orders"}
    )
    snapshot = MetadataSnapshot(snapshot.dialect, selected, snapshot.catalogs, snapshot.schemas)
    project = Project.from_snapshot(snapshot, names=lambda table: table.name)
    inputs = project.sources()
    missing = {"orders", "archived_orders"} - {table.name for table in inputs}
    if missing:
        raise SelectJoinError(f"Required inputs were not returned by discovery: {sorted(missing)}.")

    for input_table in inputs:
        project.add_model(
            f"stg.{input_table.name}",
            upstream=input_table,
            template=clean_orders,
            parameters={"missing_status": "unknown"},
            layer="staging",
            grain="order_id",
        )
    project.add_model("int.all_orders", combine_orders, layer="combine", grain="order_id")
    project.add_model(
        "features.orders",
        upstream="int.all_orders",
        template=flag_high_value,
        parameters={"threshold": threshold},
        layer="features",
        grain="order_id",
    )
    project.add_model(
        "marts.revenue",
        upstream="features.orders",
        template=summarize_orders,
        layer="marts",
        grain=("status", "is_high_value"),
    )
    return project


def postgres_snapshot(*, schema):
    """An optional user-owned adapter. Its only queries are generated metadata SELECTs."""
    dsn = os.environ.get("SELECTJOIN_DEMO_DSN")
    if not dsn:
        raise SelectJoinError("Set SELECTJOIN_DEMO_DSN to use --discover; it is never printed.")
    try:
        import psycopg
    except ImportError as error:
        raise SelectJoinError(
            "--discover requires psycopg 3; --demo needs no database driver."
        ) from error
    try:
        with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as connection:

            def fetch(query):
                with connection.cursor() as cursor:
                    cursor.execute(query.sql())
                    names = [column[0] for column in cursor.description]
                    return [dict(zip(names, values)) for values in cursor.fetchall()]

            return discover(fetch, schema=schema)
    except psycopg.Error:
        raise SelectJoinError(
            "PostgreSQL discovery failed; check connection and metadata access."
        ) from None


def demo_snapshot(*, schema):
    """Simulate discovery result rows using the bundled snapshot; no SQL is executed."""
    sample = MetadataSnapshot.load(Path(__file__).with_name("metadata.json"))

    def fetch(query):
        outputs = query.to_expression().named_selects
        if "column_name" in outputs:
            return [
                {
                    "catalog_name": table.catalog,
                    "schema_name": table.schema,
                    "table_name": table.name,
                    "column_name": column.name,
                    "data_type": column.data_type,
                    "is_nullable": column.nullable,
                    "ordinal_position": column.position,
                }
                for table in sample.tables
                if table.schema == schema
                for column in table.columns
            ]
        if "table_name" in outputs:
            return [
                {
                    "catalog_name": table.catalog,
                    "schema_name": table.schema,
                    "table_name": table.name,
                    "table_type": table.kind,
                }
                for table in sample.tables
                if table.schema == schema
            ]
        if "schema_name" in outputs:
            return [
                {"catalog_name": item.catalog, "schema_name": item.name} for item in sample.schemas
            ]
        return [{"catalog_name": name} for name in sample.catalogs]

    return discover(fetch, schema=schema)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="Simulated discovery, no database")
    mode.add_argument("--discover", action="store_true", help="Query PostgreSQL metadata only")
    mode.add_argument("--snapshot", type=Path, help="Reuse a saved snapshot offline")
    parser.add_argument("--schema", default="raw")
    parser.add_argument("--threshold", type=int, default=100)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    if args.output.exists() and not args.overwrite:
        parser.error("Choose a new output directory or explicitly use --overwrite.")
    try:
        if args.snapshot:
            snapshot = MetadataSnapshot.load(args.snapshot)
        elif args.demo:
            snapshot = demo_snapshot(schema=args.schema)
        else:
            snapshot = postgres_snapshot(schema=args.schema)
        project = build_models(snapshot, schema=args.schema, threshold=args.threshold)
        project.validate()  # No output files are written if the definitions are invalid.
        snapshot.save(args.output / "metadata.json", overwrite=args.overwrite)
        sql = project.compile_all(output=args.output / "sql", overwrite=args.overwrite)
    except (SelectJoinError, OSError) as error:
        parser.error(str(error))
    print("Simulated discovery" if args.demo else "Snapshot imported")
    for model in project.models():
        print(f"{model.layer}: {model.name} -> {args.output / 'sql'}")
    print(f"Generated {len(sql)} SQL files. Model SQL was not executed.")


if __name__ == "__main__":
    main()
