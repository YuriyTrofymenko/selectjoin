from selectjoin import model, select, source
from selectjoin.components import latest_per_key


@model(grain="customer_id")
def build():
    customers = source("customers")
    normalized = (
        select(
            customers.customer_id.cast("BIGINT").as_("customer_id"),
            customers.name.trim().as_("customer_name"),
            customers.loyalty_discount_rate.cast("DECIMAL(5, 4)").as_("loyalty_discount_rate"),
            customers.updated_at.cast("TIMESTAMP").as_("updated_at"),
        )
        .from_(customers)
        .cte("normalized_customers")
    )
    return latest_per_key(
        normalized,
        by=[normalized.customer_id],
        order_by=[
            normalized.updated_at.desc(),
            normalized.customer_name.asc(),
            normalized.loyalty_discount_rate.desc(),
        ],
    )
