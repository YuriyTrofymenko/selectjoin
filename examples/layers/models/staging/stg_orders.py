from selectjoin import model, source

from ...components.orders import clean_orders


@model(layer="staging", grain="order_id", materialization="view")
def build():
    return clean_orders(source("orders"))
