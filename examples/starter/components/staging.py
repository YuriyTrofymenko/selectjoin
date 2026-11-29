"""Reusable staging logic written as ordinary functions."""


def trim_lowercase_and_nullify_empty_status(orders):
    """Trim outer spaces, lowercase status, and replace empty strings with NULL."""
    return (
        orders.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .named("normalized_order_status")
    )
