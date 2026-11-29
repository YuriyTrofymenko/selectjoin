from selectjoin import Context, Relation, model


@model(layer="enrich", grain="order_id")
def build(ctx: Context) -> Relation:
    orders = ctx.query("int_all_orders")
    return orders.derive(
        net_amount=orders.c.gross_amount - orders.c.discount_amount,
        is_completed=orders.c.status == "completed",
    )
