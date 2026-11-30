from selectjoin import model, ref, select
from selectjoin.components import latest_per_key

COLUMNS = (
    "order_id",
    "customer_id",
    "gross_amount",
    "discount_amount",
    "status",
    "ordered_at",
    "updated_at",
)


def same_columns(orders):
    return select(*[orders.c[name] for name in COLUMNS]).from_(orders)


@model(grain="order_id")
def build():
    current = same_columns(ref("stg_orders"))
    archive = same_columns(ref("stg_archived_orders"))
    combined = current.union(archive, distinct=False).cte("all_orders")
    return latest_per_key(
        combined,
        by=[combined.order_id],
        order_by=[
            combined.updated_at.desc(),
            combined.ordered_at.desc(),
            combined.gross_amount.desc(),
            combined.discount_amount.desc(),
            combined.status.asc(),
            combined.customer_id.asc(),
        ],
    )
