from selectjoin import Query, model


@model(layer="features", grain="order_id")
def build(ctx):
    return Query.from_(ctx.ref("int_orders_customers")).derive(
        **ctx.component("components.features", "loyalty_features")()
    )
