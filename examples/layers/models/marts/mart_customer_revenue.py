from selectjoin import Query, model
from selectjoin import functions as fn


@model(layer="marts", grain="customer_id")
def build(ctx):
    return (
        Query.from_(ctx.ref("int_order_customer_features"))
        .where("is_completed")
        .aggregate(
            by=("customer_id", "customer_name"),
            order_count=fn.count(),
            net_revenue=fn.sum(fn.col("net_amount")),
            loyalty_adjusted_revenue=fn.sum(fn.col("loyalty_adjusted_amount")),
        )
    )
