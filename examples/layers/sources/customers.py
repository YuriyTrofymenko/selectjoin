from selectjoin import select, source, table

from ..components.schemas import CUSTOMER_SCHEMA


@source
def build():
    raw = table("raw.customers", schema=CUSTOMER_SCHEMA)
    return select(
        raw.customer_id,
        raw.name,
        raw.loyalty_discount_rate,
        raw.updated_at,
    ).from_(raw)
