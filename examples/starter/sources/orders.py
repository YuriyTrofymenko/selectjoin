"""Read the orders table and columns from an offline snapshot."""

from selectjoin import snapshot_table, source


@source(name="orders", description="Order records from raw.orders.")
def build():
    return snapshot_table("raw.orders", snapshot="metadata.json")
