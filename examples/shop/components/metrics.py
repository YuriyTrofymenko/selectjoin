"""Reusable output columns, imported into models."""

from selectjoin import functions as fn


def revenue_columns(orders, *, large_order_minimum=100):
    """Total revenue, and the part of it that comes from large orders."""
    return (
        fn.sum(orders.amount).as_("total_revenue"),
        fn.sum_if(orders.amount, orders.amount >= large_order_minimum).as_("large_order_revenue"),
    )
