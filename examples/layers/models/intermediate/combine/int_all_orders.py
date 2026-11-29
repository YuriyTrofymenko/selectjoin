from selectjoin import Query, model
from selectjoin.components import latest_per_key


@model(layer="combine", grain="order_id")
def build(ctx):
    columns = (
        "order_id",
        "customer_id",
        "gross_amount",
        "discount_amount",
        "status",
        "ordered_at",
        "updated_at",
    )
    current = Query.from_(ctx.ref("stg_orders")).select(*columns)
    archive = Query.from_(ctx.ref("stg_archived_orders")).select(*columns)
    return current.union(archive, distinct=False).apply(
        latest_per_key,
        by="order_id",
        order_by=(
            "updated_at DESC",
            "ordered_at DESC",
            "gross_amount DESC",
            "discount_amount DESC",
            "status ASC",
            "customer_id ASC",
        ),
    )
