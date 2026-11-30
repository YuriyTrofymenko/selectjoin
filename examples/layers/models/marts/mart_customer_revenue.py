from selectjoin import count, model, ref, select
from selectjoin import functions as fn


@model(grain="customer_id")
def build():
    orders = ref("int_order_customer_features")
    return (
        select(
            orders.customer_id,
            orders.customer_name,
            count().as_("order_count"),
            fn.sum(orders.net_amount).as_("net_revenue"),
            fn.sum(orders.loyalty_adjusted_amount).as_("loyalty_adjusted_revenue"),
        )
        .from_(orders)
        .where(orders.is_completed)
        .group_by(orders.customer_id, orders.customer_name)
    )
