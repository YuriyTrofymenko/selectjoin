from selectjoin import source, table


@source
def build():
    return table(
        "raw.orders",
        schema={
            "order_id": "BIGINT",
            "customer_id": "BIGINT",
            "status": "VARCHAR",
            "amount": "DECIMAL(18, 2)",
            "updated_at": "TIMESTAMP",
        },
    ).pipeline()
