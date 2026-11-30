"""Layer-wide policies are ordinary Python loops. Only generate SQL."""

from datetime import timedelta

from selectjoin import freshness


def build(project):
    for model in project.models(layer="staging"):
        # Historical archives have a different freshness expectation.
        if model.name == "stg_archived_orders":
            continue
        yield freshness(model, column="updated_at", max_age=timedelta(hours=24))
