"""An offline modeling script: metadata snapshot -> templates -> SQL artifacts."""

import argparse
from pathlib import Path

from selectjoin import MetadataSnapshot, Project, metadata


def clean_orders(rows, *, missing_status="unknown"):
    return (
        rows.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .replace_nulls({"status": missing_status, "amount": 0})
        .keep_first_row_per_key(
            by="order_id", order_by=["updated_at DESC", "amount DESC", "status ASC"]
        )
    )


def build_project(snapshot):
    project = Project.from_snapshot(snapshot, names=lambda table: table.name)
    for input_table in project.sources():
        project.add_model(
            f"clean.{input_table.name}",
            upstream=input_table,
            template=clean_orders,
            parameters={"missing_status": "unknown"},
            layer="staging",
            grain="order_id",
        )
    project.add_model(
        "all_orders",
        lambda run: run.query("clean.orders").union(
            run.query("clean.archived_orders"), distinct=False
        ),
        layer="combine",
    )
    project.add_model(
        "revenue_by_status",
        lambda run: run.query("all_orders").aggregate(
            by="status",
            orders=lambda row: row.c.order_id.count(),
            revenue=lambda row: row.c.amount.sum(),
        ),
        layer="marts",
        grain="status",
    )
    return project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    snapshot = MetadataSnapshot.load(Path(__file__).with_name("metadata.json"))
    print("Discovery SQL for a user-provided executor (not executed):")
    print(metadata.columns(schema="raw", dialect=snapshot.dialect).sql())
    project = build_project(snapshot)
    for name in project.compile_all(output=args.output):
        print(f"Compiled {name}: {project.columns(name)}")


if __name__ == "__main__":
    main()
