"""Features built from order attributes and customer attributes."""

from selectjoin import functions as fn


def loyalty_adjusted_amount(orders):
    """Net amount after the customer's loyalty discount; no discount counts as zero."""
    return orders.net_amount * (1 - fn.coalesce(orders.loyalty_discount_rate, 0))
