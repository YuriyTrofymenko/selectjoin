"""Reusable output columns, imported into models."""

from selectjoin import column, literal
from selectjoin import functions as fn


def revenue_columns(amount="amount", *, large_order_minimum=100):
    return {
        "total_revenue": fn.sum(fn.col(amount)),
        "large_order_revenue": fn.sum_if(
            fn.col(amount), column(amount) >= literal(large_order_minimum)
        ),
    }
