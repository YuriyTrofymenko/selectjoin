"""Reusable row filters. Import these functions into any model."""


def completed_only(orders):
    """Keep the orders whose status is 'completed'."""
    return orders.where(orders.status == "completed")
