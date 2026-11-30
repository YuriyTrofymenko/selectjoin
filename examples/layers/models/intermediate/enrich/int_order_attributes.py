from selectjoin import model, ref


@model(grain="order_id")
def build():
    orders = ref("int_all_orders")
    return orders.derive(
        net_amount=orders.gross_amount - orders.discount_amount,
        is_completed=orders.status == "completed",
    )
