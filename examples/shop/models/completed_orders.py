from selectjoin import model, source

from ..components.filters import completed_only


@model(description="Completed orders, using a shared Python component.")
def build():
    return completed_only(source("orders"))
