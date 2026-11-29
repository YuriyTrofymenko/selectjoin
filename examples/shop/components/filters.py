"""Reusable row filters. Import these functions into any model."""

from selectjoin import column, literal


def completed_only(query, *, status_column="status"):
    return query.where(column(status_column).eq(literal("completed")))
