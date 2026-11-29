"""Trim and lowercase status; nullify empty strings."""

from components.staging import trim_lowercase_and_nullify_empty_status

from selectjoin import model, source


@model(name="stg_orders", layer="staging", description="Orders with normalized status values.")
def build():
    orders = source("orders")
    return trim_lowercase_and_nullify_empty_status(orders)
