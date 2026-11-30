from selectjoin import select, source, table


@source(description="Customer details from an existing physical table.")
def build():
    raw = table("raw.customers", schema={"customer_id": "BIGINT", "name": "TEXT"})
    return select(raw.customer_id, raw.name).from_(raw)
