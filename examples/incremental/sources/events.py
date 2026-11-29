from selectjoin import select, source, table


@source(grain=("event_id", "occurred_at"))
def build():
    events = table(
        "raw.events",
        schema={
            "event_id": "BIGINT",
            "occurred_at": "TIMESTAMPTZ",
            "updated_at": "TIMESTAMPTZ",
            "event_type": "VARCHAR",
            "amount": "DECIMAL(18, 2)",
        },
    )
    # Sources describe inputs; each downstream model chooses its processing window.
    return select(
        events.event_id,
        events.occurred_at,
        events.updated_at,
        events.event_type,
        events.amount,
    ).from_(events)
