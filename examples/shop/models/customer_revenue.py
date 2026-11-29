from selectjoin import Query, model

from ..components.metrics import revenue_columns


@model(description="Revenue per customer, with a join and conditional aggregation.")
def build(ctx):
    orders = ctx.ref("completed_orders", alias="orders")
    customers = ctx.ref("customers", alias="customers")

    return (
        Query.from_(orders)
        .join(customers, on="orders.customer_id = customers.customer_id")
        .group_by("customers.customer_id", "customers.name")
        .select(
            "customers.customer_id",
            "customers.name",
            **revenue_columns("orders.amount"),
        )
    )
