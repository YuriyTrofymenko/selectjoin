from selectjoin import model, ref, select


@model(grain="order_id")
def build():
    orders = ref("int_order_attributes")
    customers = ref("stg_customers")
    return (
        select(
            orders.order_id,
            orders.customer_id,
            orders.net_amount,
            orders.is_completed,
            customers.customer_name,
            customers.loyalty_discount_rate,
        )
        .from_(orders)
        .join(customers, on=orders.customer_id == customers.customer_id, how="left")
    )
