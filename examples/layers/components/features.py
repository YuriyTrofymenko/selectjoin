"""Features built from order attributes and customer attributes."""


def loyalty_features():
    return {
        "loyalty_adjusted_amount": "net_amount * (1 - COALESCE(loyalty_discount_rate, 0))",
    }
