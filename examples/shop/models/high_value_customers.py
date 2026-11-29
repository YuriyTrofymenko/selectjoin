from selectjoin import Query, model


@model(description="An example downstream model you can change and recompile.")
def build(ctx):
    return (
        Query.from_(ctx.ref("customer_revenue"))
        .where("total_revenue >= 1000")
        .select("customer_id", "name", "total_revenue")
        .order_by("total_revenue DESC")
    )
