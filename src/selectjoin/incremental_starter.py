"""Bundled, local-only starter files; kept in sync with the runnable example."""

INCREMENTAL_FILES = {
    "selectjoin.toml": """
dialect = "duckdb"

[windows.daily]
days = 1
overlap_hours = 6
timezone = "UTC"
timestamp_type = "TIMESTAMPTZ"
# For a backfill, replace the relative window with explicit bounds:
# start = "2026-10-01T00:00:00Z"
# end = "2026-10-05T00:00:00Z"
""",
    ".gitignore": """
target/
__pycache__/
*.py[cod]
""",
    "README.md": """
# Bounded event batches

Run these from this directory with SelectJoin installed:

```sh
selectjoin check --as-of 2026-10-10
selectjoin inspect stg_events --as-of 2026-10-10
selectjoin compile stg_events --materialize --as-of 2026-10-10
selectjoin compile stg_events --materialize --full-refresh
selectjoin serve --as-of 2026-10-10
```

`windows.daily` selects the last complete UTC day, with six hours of overlap at
the start. The example date selects October 8 at 18:00 through October 10 at
00:00, with an exclusive end. Configure days, overlap, timezone, and timestamp
type in `selectjoin.toml`, or supply exact `start`/`end` bounds for a backfill.

The source declares the full input. The staging model filters its event batch
before deduplication, using `build(run)` and `run.window("daily").predicate(...)`.
The staging model keeps the latest version per immutable `(event_id, occurred_at)`
and generates MERGE SQL.
The target match is also bounded on `occurred_at`. MERGE requires an existing
target, unique non-null batch keys, and stable key columns. Full refresh compiles
all history into CREATE TABLE SQL; it does not replace an existing table.

The example assumes `raw.events` exists when SQL is eventually run. No tables,
credentials, or database connections are needed to generate it here. Older late
arrivals need a backfill. Deletes and persisted watermarks are not implemented.

The model header groups merge settings into `materialization=Incremental(...)`.
`key` becomes the existing merge key; `partition_by`/`window` bound matching and
do not create physical partitions. The source remains usable by full-history
models. `latest_per_key` receives a named `incoming_events` CTE and scoped Python
columns; no SQL strings or component registration are required.

To create an independent playground:

```sh
selectjoin init /tmp/selectjoin-incremental-playground --template incremental
```
""",
    "sources/events.py": """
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
""",
    "models/staging/stg_events.py": """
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
""",
}
