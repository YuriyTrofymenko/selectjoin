from selectjoin import Query, source


@source(description="Orders from an existing physical table.")
def build(ctx):
    # This declares a table name; it does not open a connection.
    return Query.from_(ctx.table("raw.orders")).select(
        "order_id", "customer_id", "amount", "status", "ordered_at"
    )
