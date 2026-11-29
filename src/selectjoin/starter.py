"""The starter project is bundled in the wheel, not fetched from a service."""

from pathlib import Path

from .api import SelectJoinError
from .incremental_starter import INCREMENTAL_FILES
from .layer_starter import LAYER_FILES
from .minimal_starter import MINIMAL_FILES, STAGING_FILES

FILES = {
    "selectjoin.toml": """dialect = "duckdb"
sources = "sources"
models = "models"
""",
    ".gitignore": """target/
__pycache__/
*.py[cod]
""",
    "components/filters.py": '''"""Reusable row filters. Import these functions into any model."""

from selectjoin import column, literal


def completed_only(query, *, status_column="status"):
    return query.where(column(status_column).eq(literal("completed")))
''',
    "components/metrics.py": '''"""Reusable output columns, imported into models."""

from selectjoin import column, literal
from selectjoin import functions as fn


def revenue_columns(amount="amount", *, large_order_minimum=100):
    return {
        "total_revenue": fn.sum(fn.col(amount)),
        "large_order_revenue": fn.sum_if(
            fn.col(amount), column(amount) >= literal(large_order_minimum)
        ),
    }
''',
    "sources/orders.py": """from selectjoin import Query, source


@source(description="Orders from an existing physical table.")
def build(ctx):
    # This declares a table name; it does not open a connection.
    return Query.from_(ctx.table("raw.orders")).select(
        "order_id", "customer_id", "amount", "status", "ordered_at"
    )
""",
    "sources/customers.py": """from selectjoin import Query, source


@source(description="Customer details from an existing physical table.")
def build(ctx):
    return Query.from_(ctx.table("raw.customers")).select("customer_id", "name")
""",
    "models/completed_orders.py": """from selectjoin import Query, model

from ..components.filters import completed_only


@model(description="Completed orders, using a shared Python component.")
def build(ctx):
    orders = Query.from_(ctx.ref("orders"))
    return orders.apply(completed_only)
""",
    "models/customer_revenue.py": """from selectjoin import Query, model

from ..components.metrics import revenue_columns


@model(description="Revenue per customer, with a join and conditional aggregation.")
def build(ctx):
    orders = ctx.ref("completed_orders", alias="orders")
    customers = ctx.ref("customers", alias="customers")

    return (
        Query.from_(orders)
        .join(customers, on="orders.customer_id = customers.customer_id")
        .group_by("customers.customer_id", "customers.name")
        .select(
            "customers.customer_id",
            "customers.name",
            **revenue_columns("orders.amount"),
        )
    )
""",
    "models/high_value_customers.py": """from selectjoin import Query, model


@model(description="An example downstream model you can change and recompile.")
def build(ctx):
    return (
        Query.from_(ctx.ref("customer_revenue"))
        .where("total_revenue >= 1000")
        .select("customer_id", "name", "total_revenue")
        .order_by("total_revenue DESC")
    )
""",
    "README.md": """# SelectJoin starter

From this directory, with SelectJoin installed:

```sh
selectjoin list
selectjoin check
selectjoin compile customer_revenue
selectjoin deps customer_revenue --upstream --downstream
selectjoin compile --all --output target/sql
```

Change `raw.orders` and `raw.customers` in `sources/` to your table names.
Edit Python functions in `models/` and recompile. SQL is only generated;
no tables, credentials, database connection, or data are needed to try this.
Use `--force` when regenerating existing output files.

The `dialect` in `selectjoin.toml` controls Query/ctx.sql parsing and SQL output.
Use `selectjoin compile NAME --dialect postgres` for another output dialect.
Each source and model has a unique filename-derived name across both folders.
Subfolders give dotted names, for example `models/finance/revenue.py` is
`finance.revenue`. Files beginning with `_` are helpers, not units.

Reusable Python functions live in `components/`:
- `filters.py` transforms a Query, e.g. `orders.apply(completed_only)`.
- `metrics.py` returns named columns, e.g. `.select(**revenue_columns("amount"))`.

Import them into any model with `from ..components.filters import completed_only`
or `from ..components.metrics import revenue_columns`. Add another leading dot
for another nested model folder. They are ordinary Python functions, with no
registration step or component decorator.

Query clauses return independent queries so components can be reused safely.
`select()` replaces output columns; an unprojected Query starts with SELECT *.
`select("customer_id", revenue=fn.sum(fn.col("amount")))` names an output column.
Import package expressions with `from selectjoin import functions as fn`.
The original SQLGlot builders (`select`, `exp`) still work for advanced SQL.
""",
}


def init_project(
    path: str | Path, *, template: str = "minimal", include_staging: bool = False
) -> Path:
    templates = {
        "minimal": MINIMAL_FILES,
        "shop": FILES,
        "layers": LAYER_FILES,
        "incremental": INCREMENTAL_FILES,
    }
    if template not in templates:
        raise SelectJoinError(f"Unknown project template '{template}'.")
    if include_staging and template != "minimal":
        raise SelectJoinError("--include-staging applies to the minimal starter; omit --template.")
    files = dict(templates[template])
    if include_staging:
        files.update(STAGING_FILES)
    root = Path(path).resolve()
    if root.exists() and not root.is_dir():
        raise SelectJoinError(f"Project path is not a directory: {root}")
    conflicts = [name for name in files if (root / name).exists()]
    if conflicts:
        raise SelectJoinError("Refusing to replace existing files: " + ", ".join(conflicts))
    for name in files:
        file = root / name
        if any(parent.exists() and not parent.is_dir() for parent in file.parents):
            raise SelectJoinError(f"Project file has a non-directory parent: {file}")
    for name, content in files.items():
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
    return root
