from selectjoin import model, ref, source


@model(grain="order_id")
def build():
    orders = ref("cleaned_orders").pipeline()
    customers = source("customers").pipeline()
    return orders.keep_rows_matching(customers, on="customer_id")
