from selectjoin import model, ref, select


@model(description="An example downstream model you can change and recompile.")
def build():
    revenue = ref("customer_revenue")
    return (
        select(revenue.customer_id, revenue.name, revenue.total_revenue)
        .from_(revenue)
        .where(revenue.total_revenue >= 1000)
        .order_by(revenue.total_revenue.desc())
    )
