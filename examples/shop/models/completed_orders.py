from selectjoin import Query, model

from ..components.filters import completed_only


@model(description="Completed orders, using a shared Python component.")
def build(ctx):
    orders = Query.from_(ctx.ref("orders"))
    return orders.apply(completed_only)
