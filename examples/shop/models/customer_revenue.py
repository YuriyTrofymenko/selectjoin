from selectjoin import model, ref, select, source

from ..components.metrics import revenue_columns


@model(description="Revenue per customer, with a join and conditional aggregation.")
def build():
    orders = ref("completed_orders")
    customers = source("customers")
    return (
        select(customers.customer_id, customers.name, *revenue_columns(orders))
        .from_(orders)
        .join(customers, on=orders.customer_id == customers.customer_id)
        .group_by(customers.customer_id, customers.name)
    )
