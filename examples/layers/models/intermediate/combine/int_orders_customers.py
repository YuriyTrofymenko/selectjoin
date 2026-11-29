from selectjoin import Query, model


@model(layer="combine", grain="order_id")
def build(ctx):
    orders = ctx.ref("int_order_attributes", alias="orders")
    customers = ctx.ref("stg_customers", alias="customers")
    return (
        Query.from_(orders)
        .join(customers, on="orders.customer_id = customers.customer_id", how="left")
        .select(
            "orders.order_id",
            "orders.customer_id",
            "orders.net_amount",
            "orders.is_completed",
            "customers.customer_name",
            "customers.loyalty_discount_rate",
        )
    )
