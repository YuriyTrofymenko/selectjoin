from selectjoin import select, source, table


@source(description="Orders from an existing physical table.")
def build():
    # This declares a table name and its columns; it does not open a connection.
    raw = table(
        "raw.orders",
        schema={
            "order_id": "BIGINT",
            "customer_id": "BIGINT",
            "amount": "DECIMAL(18, 2)",
            "status": "TEXT",
            "ordered_at": "TIMESTAMP",
        },
    )
    return select(raw.order_id, raw.customer_id, raw.amount, raw.status, raw.ordered_at).from_(raw)
