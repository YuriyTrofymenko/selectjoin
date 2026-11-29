from selectjoin import Context, Incremental, model, select, source
from selectjoin.components import latest_per_key


@model(
    grain=("event_id", "occurred_at"),
    relation="analytics.events",
    materialization=Incremental(
        strategy="merge",
        key=("event_id", "occurred_at"),
        partition_by="occurred_at",
        window="daily",
    ),
)
def build(run: Context):
    events = source("events")
    batch = select(
        events.event_id,
        events.occurred_at,
        events.updated_at,
        events.event_type,
        events.amount,
    ).from_(events)
    if run.is_incremental:
        batch = batch.where(run.window("daily").predicate(events.occurred_at))
    incoming = batch.cte("incoming_events")
    return latest_per_key(
        incoming,
        by=[incoming.event_id, incoming.occurred_at],
        order_by=[incoming.updated_at.desc(), incoming.event_type.asc(), incoming.amount.desc()],
    )
