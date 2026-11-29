from selectjoin import source, table


@source
def build():
    return table("raw.customers", schema={"customer_id": "BIGINT"}).pipeline()
