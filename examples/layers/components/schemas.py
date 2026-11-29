"""Offline input contracts. No database connection is needed."""

ORDER_SCHEMA = {
    "order_id": "BIGINT",
    "customer_id": "BIGINT",
    "amount": "DECIMAL(18, 2)",
    "discount": "DECIMAL(18, 2)",
    "status": "VARCHAR",
    "ordered_at": "TIMESTAMP",
    "updated_at": "TIMESTAMP",
}
CUSTOMER_SCHEMA = {
    "customer_id": "BIGINT",
    "name": "VARCHAR",
    "loyalty_discount_rate": "DECIMAL(8, 4)",
    "updated_at": "TIMESTAMP",
}
