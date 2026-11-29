from selectjoin import model, source

from ...components.orders import clean_orders


@model(grain="order_id", materialization="view")
def build():
    # The staging folder supplies the layer; the same recipe works on another source.
    return clean_orders(source("archived_orders"))
