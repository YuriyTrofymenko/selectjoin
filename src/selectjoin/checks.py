"""Reusable SQL checks. A check query returns rows only when its rule fails."""

from dataclasses import dataclass
from datetime import timedelta

from sqlglot import exp

from .api import Context, SelectJoinError, literal
from .api import column as sql_column
from .query import Query


@dataclass(frozen=True)
class Check:
    """A named failure query associated with a model or source."""

    name: str
    model: str
    query: Query | exp.Query
    description: str = ""


def freshness(model, *, column: str, max_age: timedelta, name: str | None = None) -> Check:
    """Check MAX(column); empty and all-null inputs fail. Never execute SQL."""
    model_name = model if isinstance(model, str) else getattr(model, "name", None)
    if not isinstance(model_name, str) or not model_name:
        raise SelectJoinError("freshness requires a model or source name.")
    if not isinstance(column, str) or not column.strip():
        raise SelectJoinError("freshness column must be a non-empty output column name.")
    if not isinstance(max_age, timedelta):
        raise SelectJoinError("freshness max_age must be a datetime.timedelta.")
    seconds = max_age.days * 86400 + max_age.seconds
    if seconds <= 0 or max_age.microseconds:
        raise SelectJoinError("freshness max_age must be positive whole seconds.")
    # Identifiers, values, and intervals are AST nodes, never interpolated SQL.
    timestamp = exp.column(column, quoted=True)
    cutoff = exp.TimestampSub(
        this=exp.CurrentTimestamp(),
        expression=literal(seconds),
        unit=exp.Var(this="SECOND"),
    )
    context = Context(model_name, "model", "duckdb")
    latest = Query.from_(context.ref(model_name)).select(latest_at=exp.Max(this=timestamp))
    query = (
        Query.from_(latest.as_("freshness_input"))
        .select(
            model_name=literal(model_name),
            latest_at=sql_column("latest_at"),
            cutoff_at=cutoff,
        )
        .where(
            exp.or_(
                exp.Is(this=sql_column("latest_at"), expression=exp.Null()),
                exp.LT(this=sql_column("latest_at"), expression=cutoff.copy()),
            )
        )
    )
    return Check(
        name or f"{model_name}.freshness",
        model_name,
        query,
        f"Newest {column} must be at most {int(seconds)} seconds old; empty/all-null fail.",
    )
