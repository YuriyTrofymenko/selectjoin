from selectjoin import Query, source


@source(description="Customer details from an existing physical table.")
def build(ctx):
    return Query.from_(ctx.table("raw.customers")).select("customer_id", "name")
