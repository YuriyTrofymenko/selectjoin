"""Bundled, local-only starter files; kept in sync with the runnable example."""

LAYER_FILES = {
    "selectjoin.toml": """
dialect = "duckdb"
sources = "sources"
models = "models"

# Add another use case without changing the compiler:
# [layers.snapshots]
# path = "intermediate/snapshots"
# prefix = "int_"
# description = "Build historical object snapshots."
""",
    ".gitignore": """
target/
__pycache__/
*.py[cod]
""",
    "scripts/checks.py": '''
"""Layer-wide policies are ordinary Python loops. Only generate SQL."""

from datetime import timedelta

from selectjoin import freshness


def build(project):
    for model in project.models(layer="staging"):
        # Historical archives have a different freshness expectation.
        if model.name == "stg_archived_orders":
            continue
        yield freshness(model, column="updated_at", max_age=timedelta(hours=24))
''',
    "scripts/data_dictionary.py": r'''
"""Write a Markdown data dictionary: every model, its grain, and its columns."""


def run(project, layer: str = "", output: str = "target/data_dictionary.md"):
    """Options: --layer limits it to one layer; --output chooses the file."""
    models = project.models(layer=layer or None)
    lines = ["# Data dictionary", ""]
    for model in models:
        notes = model.column_descriptions or {}
        lines += [f"## {model.name}", ""]
        if model.description:
            lines += [model.description, ""]
        lines += [
            f"Layer: {model.layer}. Grain: {', '.join(model.grain) or 'not declared'}.",
            "",
            "| Column | Type | Description |",
            "| --- | --- | --- |",
            *[
                f"| {name} | {kind} | {notes.get(name, '')} |"
                for name, kind in model.columns.items()
            ],
            "",
        ]
    target = project.root / output
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {output}: {len(models)} models")
''',
    "components/schemas.py": '''
"""Offline input contracts. No database connection is needed."""

ORDER_SCHEMA = {
    "order_id": "BIGINT",
    "customer_id": "BIGINT",
    "amount": "DECIMAL(18, 2)",
    "discount": "DECIMAL(18, 2)",
    "status": "VARCHAR",
    "ordered_at": "TIMESTAMP",
    "updated_at": "TIMESTAMP",
}
CUSTOMER_SCHEMA = {
    "customer_id": "BIGINT",
    "name": "VARCHAR",
    "loyalty_discount_rate": "DECIMAL(8, 4)",
    "updated_at": "TIMESTAMP",
}
''',
    "components/orders.py": '''
"""Expression and query components shared by current and archived orders."""

from selectjoin import select
from selectjoin.components import latest_per_key


def normalize_status(status):
    return status.trim().lower()


def clean_orders(orders):
    normalized = (
        select(
            orders.order_id.cast("BIGINT").as_("order_id"),
            orders.customer_id.cast("BIGINT").as_("customer_id"),
            orders.amount.cast("DECIMAL(18, 2)").as_("gross_amount"),
            orders.discount.cast("DECIMAL(18, 2)").as_("discount_amount"),
            normalize_status(orders.status).as_("status"),
            orders.ordered_at.cast("TIMESTAMP").as_("ordered_at"),
            orders.updated_at.cast("TIMESTAMP").as_("updated_at"),
        )
        .from_(orders)
        .cte("normalized_orders")
    )
    return latest_per_key(
        normalized,
        by=[normalized.order_id],
        order_by=[
            normalized.updated_at.desc(),
            normalized.ordered_at.desc(),
            normalized.gross_amount.desc(),
            normalized.discount_amount.desc(),
            normalized.status.asc(),
            normalized.customer_id.asc(),
        ],
    )
''',
    "components/features.py": '''
"""Features built from order attributes and customer attributes."""

from selectjoin import functions as fn


def loyalty_adjusted_amount(orders):
    """Net amount after the customer's loyalty discount; no discount counts as zero."""
    return orders.net_amount * (1 - fn.coalesce(orders.loyalty_discount_rate, 0))
''',
    "sources/orders.py": """
from selectjoin import select, source, table

from ..components.schemas import ORDER_SCHEMA


@source
def build():
    raw = table("raw.orders", schema=ORDER_SCHEMA)
    return select(
        raw.order_id,
        raw.customer_id,
        raw.amount,
        raw.discount,
        raw.status,
        raw.ordered_at,
        raw.updated_at,
    ).from_(raw)
""",
    "sources/archived_orders.py": """
from selectjoin import select, source, table

from ..components.schemas import ORDER_SCHEMA


@source
def build():
    raw = table("raw.archived_orders", schema=ORDER_SCHEMA)
    return select(
        raw.order_id,
        raw.customer_id,
        raw.amount,
        raw.discount,
        raw.status,
        raw.ordered_at,
        raw.updated_at,
    ).from_(raw)
""",
    "sources/customers.py": """
from selectjoin import select, source, table

from ..components.schemas import CUSTOMER_SCHEMA


@source
def build():
    raw = table("raw.customers", schema=CUSTOMER_SCHEMA)
    return select(
        raw.customer_id,
        raw.name,
        raw.loyalty_discount_rate,
        raw.updated_at,
    ).from_(raw)
""",
    "models/staging/stg_orders.py": """
from selectjoin import model, source

from ...components.orders import clean_orders


@model(layer="staging", grain="order_id", materialization="view")
def build():
    return clean_orders(source("orders"))
""",
    "models/staging/stg_archived_orders.py": """
from selectjoin import model, source

from ...components.orders import clean_orders


@model(grain="order_id", materialization="view")
def build():
    # The staging folder supplies the layer; the same recipe works on another source.
    return clean_orders(source("archived_orders"))
""",
    "models/staging/stg_customers.py": """
from selectjoin import model, select, source
from selectjoin.components import latest_per_key


@model(grain="customer_id")
def build():
    customers = source("customers")
    normalized = (
        select(
            customers.customer_id.cast("BIGINT").as_("customer_id"),
            customers.name.trim().as_("customer_name"),
            customers.loyalty_discount_rate.cast("DECIMAL(5, 4)").as_("loyalty_discount_rate"),
            customers.updated_at.cast("TIMESTAMP").as_("updated_at"),
        )
        .from_(customers)
        .cte("normalized_customers")
    )
    return latest_per_key(
        normalized,
        by=[normalized.customer_id],
        order_by=[
            normalized.updated_at.desc(),
            normalized.customer_name.asc(),
            normalized.loyalty_discount_rate.desc(),
        ],
    )
""",
    "models/intermediate/combine/int_all_orders.py": """
from selectjoin import model, ref, select
from selectjoin.components import latest_per_key

COLUMNS = (
    "order_id",
    "customer_id",
    "gross_amount",
    "discount_amount",
    "status",
    "ordered_at",
    "updated_at",
)


def same_columns(orders):
    return select(*[orders.c[name] for name in COLUMNS]).from_(orders)


@model(grain="order_id")
def build():
    current = same_columns(ref("stg_orders"))
    archive = same_columns(ref("stg_archived_orders"))
    combined = current.union(archive, distinct=False).cte("all_orders")
    return latest_per_key(
        combined,
        by=[combined.order_id],
        order_by=[
            combined.updated_at.desc(),
            combined.ordered_at.desc(),
            combined.gross_amount.desc(),
            combined.discount_amount.desc(),
            combined.status.asc(),
            combined.customer_id.asc(),
        ],
    )
""",
    "models/intermediate/enrich/int_order_attributes.py": """
from selectjoin import model, ref


@model(grain="order_id")
def build():
    orders = ref("int_all_orders")
    return orders.derive(
        net_amount=orders.gross_amount - orders.discount_amount,
        is_completed=orders.status == "completed",
    )
""",
    "models/intermediate/combine/int_orders_customers.py": """
from selectjoin import model, ref, select


@model(grain="order_id")
def build():
    orders = ref("int_order_attributes")
    customers = ref("stg_customers")
    return (
        select(
            orders.order_id,
            orders.customer_id,
            orders.net_amount,
            orders.is_completed,
            customers.customer_name,
            customers.loyalty_discount_rate,
        )
        .from_(orders)
        .join(customers, on=orders.customer_id == customers.customer_id, how="left")
    )
""",
    "models/intermediate/features/int_order_customer_features.py": """
from selectjoin import model, ref

from ....components.features import loyalty_adjusted_amount


@model(grain="order_id")
def build():
    orders = ref("int_orders_customers")
    return orders.derive(loyalty_adjusted_amount=loyalty_adjusted_amount(orders))
""",
    "models/marts/mart_customer_revenue.py": """
from selectjoin import count, model, ref, select
from selectjoin import functions as fn


@model(grain="customer_id")
def build():
    orders = ref("int_order_customer_features")
    return (
        select(
            orders.customer_id,
            orders.customer_name,
            count().as_("order_count"),
            fn.sum(orders.net_amount).as_("net_revenue"),
            fn.sum(orders.loyalty_adjusted_amount).as_("loyalty_adjusted_revenue"),
        )
        .from_(orders)
        .where(orders.is_completed)
        .group_by(orders.customer_id, orders.customer_name)
    )
""",
    "README.md": """
# Layered modeling example

```sh
selectjoin layers
selectjoin list --layer staging
selectjoin check
selectjoin compile mart_customer_revenue
selectjoin deps mart_customer_revenue --upstream
selectjoin compile --layer marts --output target/marts
selectjoin checks --layer staging
selectjoin compile-checks --layer staging --output target/checks
selectjoin new order_flags --layer enrich --from stg_orders --grain order_id
```

Sources declare example physical table names; no tables or data are needed to compile.

| Layer | Folder | Prefix | Use case |
| --- | --- | --- | --- |
| staging | models/staging | stg_ | Rename, cast, clean, deduplicate |
| enrich | models/intermediate/enrich | int_ | Attributes from one table |
| combine | models/intermediate/combine | int_ | Join or union tables |
| features | models/intermediate/features | int_ | Attributes from combined inputs |
| marts | models/marts | mart_ | Outputs for end users, including aggregates |

These are optional categories, with no mandatory dependency sequence.
The example combines current and archived orders, enriches the combined table,
joins customers, calculates a loyalty feature, and aggregates customer revenue.
Names used in source()/ref() are filenames, e.g. stg_orders; layer folders are omitted.

`grain="order_id"` describes what one row represents. It does not verify uniqueness
against a database. Joins may multiply rows; choose keys and grains deliberately.
`latest_per_key` requires explicit output columns and explicit ordering; include
tie breakers when different records can share the same timestamp.

The staging models use `select(...).from_(...)`, direct column expressions, named
`.cte()` steps, and `latest_per_key(...)` for deduplication. The intermediate
models retain the compatible Query/Relation API for now. Use `.select()` for
renaming and casts, `.apply(latest_per_key, ...)` for deduplication,
`.derive(**attributes)` for added columns, `.join()`/`.union()` for combinations,
and `.aggregate(by=..., **metrics)` for grouped outputs. `derive` and `aggregate`
operate on unqualified output column names. Separate derive calls can depend on
attributes from previous calls. Attributes in one call share the same input.

Reusable Python functions live in components/ and are imported into models.
For example, `components/orders.py` defines an expression helper
`normalize_status(status)` and a query helper `clean_orders(orders)`.
Both current and archived staging models import the same cleaning recipe:

```python
from selectjoin import model, source
from ...components.orders import clean_orders

@model(grain="order_id", materialization="view")
def build():
    return clean_orders(source("orders"))
```

Edit that component and recompile to change both models. A source definition uses
`@source`, `build()`, and `table("raw.orders", schema=...)`. Ordinary models do not
need a context argument; `build(run)` or the older `build(ctx)` can request one.
Use `orders.c["alias"]` for columns whose names collide with Table methods.

The package also supplies selectjoin.components.latest_per_key.

Layer-wide policies live in `scripts/checks.py`. Its `build(project)` function loops over
`project.models(layer="staging")` and yields freshness checks. Change the column,
threshold, or exceptions in ordinary Python; new models are picked up on reload.
The example excludes the historical archive from the 24-hour policy.

`compile-checks` generates standalone failure queries with their upstream models.
Freshness compares the newest non-null timestamp to the database current time;
empty/all-null inputs also produce a failure row. It does not check every row's
age. Zero rows mean the rule passed **when the query is eventually run**.
No SQL is executed here. `selectjoin check` validates and compiles definitions,
and cannot report whether the actual data is fresh.

Add or customize a category in selectjoin.toml:

```toml
[layers.snapshots]
path = "intermediate/snapshots"
prefix = "int_"
description = "Historical object snapshots"
```

Then use `selectjoin new customer_history --layer snapshots --from stg_customers`.
The scaffold is a starting query; edit its Python file to add your business logic.
Existing unlayered models and native SQLGlot builders continue to work.

To watch model and component edits:

```sh
selectjoin watch stg_orders
selectjoin compile stg_orders --local
selectjoin inspect stg_orders --json
```

SQL-like clauses describe one SQL block. Use a named `.cte("step")` when a later
filter must see the output of an earlier limit, calculation, or window function.
The generated SQL uses CTEs; no queries are executed.
""",
}
