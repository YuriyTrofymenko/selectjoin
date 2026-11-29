"""Compile a snapshot -> reusable component -> features -> aggregate -> report, offline."""

import argparse
from pathlib import Path

from selectjoin import FunctionRegistry, MetadataSnapshot, Project, case, rows_between
from selectjoin import functions as fn

functions = FunctionRegistry().register(
    "replace_null_status_with_unknown",
    lambda value: value.replace_nulls("unknown"),
    arity=1,
    returns="TEXT",
)


def stage_orders(rows):
    # Components are ordinary reusable Python functions over query objects.
    return (
        rows.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .named("cleaned_orders")
    )


def add_features(rows):
    return rows.derive(
        status_label=functions.replace_null_status_with_unknown(rows.c.status),
        order_month=fn.date_trunc("month", rows.c.ordered_at),
        amount_band=case().when(rows.c.amount >= 100, "large").otherwise("regular"),
        customer_running_amount=fn.sum(rows.c.amount).over(
            partition_by=rows.c.customer_id,
            order_by=[rows.c.ordered_at, rows.c.order_id],
            frame=rows_between(),
        ),
        previous_order_amount=fn.lag(rows.c.amount).over(
            partition_by=rows.c.customer_id,
            order_by=[rows.c.ordered_at, rows.c.order_id],
        ),
    ).named("calculated_order_features")


def build_models(snapshot):
    project = Project.from_snapshot(snapshot, names=lambda table: table.name)
    project.add_model(
        "stg_orders", upstream="orders", template=stage_orders, layer="staging", grain="order_id"
    )
    project.add_model(
        "order_features", upstream="stg_orders", template=add_features, layer="features"
    )
    project.add_model(
        "monthly_revenue",
        lambda run: run.query("order_features").aggregate(
            by="order_month",
            orders=fn.count().cast("BIGINT"),
            revenue=lambda rows: fn.sum(rows.c.amount),
            completed_revenue=lambda rows: fn.sum(
                rows.c.amount, where=rows.c.status_label == "completed"
            ),
            median_amount=lambda rows: fn.percentile(rows.c.amount, 0.5),
        ),
        layer="marts",
        grain="order_month",
    )
    project.add_model(
        "revenue_report",
        lambda run: (
            run.query("monthly_revenue")
            .where(
                lambda rows: rows.c.revenue >= fn.param("minimum_revenue", dtype="DECIMAL(18, 2)")
            )
            .order_by("order_month")
        ),
        layer="marts",
    )
    return project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dialect", choices=("duckdb", "postgres"), default="duckdb")
    args = parser.parse_args()
    snapshot = MetadataSnapshot.load(Path(__file__).parents[1] / "starter" / "metadata.json")
    project = build_models(snapshot)
    compiled = project.compile_parameters(
        "revenue_report", {"minimum_revenue": 100}, dialect=args.dialect
    )
    print(compiled.sql)
    print("Bind separately with your executor:", dict(compiled.parameters))


if __name__ == "__main__":
    main()
