"""Expression and query components shared by current and archived orders."""

from selectjoin import select
from selectjoin.components import latest_per_key


def normalize_status(status):
    return status.trim().lower()


def clean_orders(orders):
    normalized = (
        select(
            orders.order_id.cast("BIGINT").as_("order_id"),
            orders.customer_id.cast("BIGINT").as_("customer_id"),
            orders.amount.cast("DECIMAL(18, 2)").as_("gross_amount"),
            orders.discount.cast("DECIMAL(18, 2)").as_("discount_amount"),
            normalize_status(orders.status).as_("status"),
            orders.ordered_at.cast("TIMESTAMP").as_("ordered_at"),
            orders.updated_at.cast("TIMESTAMP").as_("updated_at"),
        )
        .from_(orders)
        .cte("normalized_orders")
    )
    return latest_per_key(
        normalized,
        by=[normalized.order_id],
        order_by=[
            normalized.updated_at.desc(),
            normalized.ordered_at.desc(),
            normalized.gross_amount.desc(),
            normalized.discount_amount.desc(),
            normalized.status.asc(),
            normalized.customer_id.asc(),
        ],
    )
