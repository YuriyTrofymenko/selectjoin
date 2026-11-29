from selectjoin import model, source

from ..components.cleaning import clean_orders


@model(grain="order_id")
def build():
    orders = source("orders").pipeline()
    return orders.apply(clean_orders, missing_status="unknown")
