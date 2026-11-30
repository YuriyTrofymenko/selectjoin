from selectjoin import model, ref

from ....components.features import loyalty_adjusted_amount


@model(grain="order_id")
def build():
    orders = ref("int_orders_customers")
    return orders.derive(loyalty_adjusted_amount=loyalty_adjusted_amount(orders))
