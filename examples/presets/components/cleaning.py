"""A user-owned recipe: no registration or inheritance required."""


def clean_orders(orders, *, missing_status="unknown"):
    return (
        orders.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .replace_nulls({"status": missing_status, "amount": 0})
        .keep_first_row_per_key(
            by="order_id",
            order_by=["updated_at DESC", "amount DESC", "status ASC", "customer_id ASC"],
        )
    )
