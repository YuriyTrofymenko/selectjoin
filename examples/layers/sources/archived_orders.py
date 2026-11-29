from selectjoin import select, source, table

from ..components.schemas import ORDER_SCHEMA


@source
def build():
    raw = table("raw.archived_orders", schema=ORDER_SCHEMA)
    return select(
        raw.order_id,
        raw.customer_id,
        raw.amount,
        raw.discount,
        raw.status,
        raw.ordered_at,
        raw.updated_at,
    ).from_(raw)
