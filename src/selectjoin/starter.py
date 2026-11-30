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


def completed_only(orders):
    """Keep the orders whose status is 'completed'."""
    return orders.where(orders.status == "completed")
''',
    "components/metrics.py": '''"""Reusable output columns, imported into models."""

from selectjoin import functions as fn


def revenue_columns(orders, *, large_order_minimum=100):
    """Total revenue, and the part of it that comes from large orders."""
    return (
        fn.sum(orders.amount).as_("total_revenue"),
        fn.sum_if(orders.amount, orders.amount >= large_order_minimum).as_("large_order_revenue"),
    )
''',
    "sources/orders.py": """from selectjoin import select, source, table


@source(description="Orders from an existing physical table.")
def build():
    # This declares a table name and its columns; it does not open a connection.
    raw = table(
        "raw.orders",
        schema={
            "order_id": "BIGINT",
            "customer_id": "BIGINT",
            "amount": "DECIMAL(18, 2)",
            "status": "TEXT",
            "ordered_at": "TIMESTAMP",
        },
    )
    return select(raw.order_id, raw.customer_id, raw.amount, raw.status, raw.ordered_at).from_(raw)
""",
    "sources/customers.py": """from selectjoin import select, source, table


@source(description="Customer details from an existing physical table.")
def build():
    raw = table("raw.customers", schema={"customer_id": "BIGINT", "name": "TEXT"})
    return select(raw.customer_id, raw.name).from_(raw)
""",
    "models/completed_orders.py": """from selectjoin import model, source

from ..components.filters import completed_only


@model(description="Completed orders, using a shared Python component.")
def build():
    return completed_only(source("orders"))
""",
    "models/customer_revenue.py": """from selectjoin import model, ref, select, source

from ..components.metrics import revenue_columns


@model(description="Revenue per customer, with a join and conditional aggregation.")
def build():
    orders = ref("completed_orders")
    customers = source("customers")
    return (
        select(customers.customer_id, customers.name, *revenue_columns(orders))
        .from_(orders)
        .join(customers, on=orders.customer_id == customers.customer_id)
        .group_by(customers.customer_id, customers.name)
    )
""",
    "models/high_value_customers.py": """from selectjoin import model, ref, select


@model(description="An example downstream model you can change and recompile.")
def build():
    revenue = ref("customer_revenue")
    return (
        select(revenue.customer_id, revenue.name, revenue.total_revenue)
        .from_(revenue)
        .where(revenue.total_revenue >= 1000)
        .order_by(revenue.total_revenue.desc())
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

Change `raw.orders` and `raw.customers` in `sources/` to your table names and
columns. Edit the Python functions in `models/` and compile again. SQL is only
generated: no tables, credentials, database connection, or data are needed.
Use `--force` when regenerating existing output files.

## How the models are written

Every file follows the same pattern:

- `build()` takes no arguments and returns a query.
- `source("name")` references a source and `ref("name")` references a model.
- Columns are attributes: `orders.amount`, `customers.name`.
- `select(...).from_(...)` describes one SQL block, with `.where()`, `.join()`,
  `.group_by()`, and `.order_by()`.

Reusable Python functions live in `components/`:

- `filters.py` takes a relation and returns it filtered: `completed_only(orders)`.
- `metrics.py` returns output columns: `select(..., *revenue_columns(orders))`.

Import them with `from ..components.filters import completed_only`. They are
ordinary Python functions, with no registration step and no decorator.

The `dialect` in `selectjoin.toml` controls the SQL that is generated. Use
`selectjoin compile NAME --dialect postgres` for another dialect. Each source and
model is named after its file, and names are unique across both folders. Files
beginning with `_` are helpers, not units.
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
        # Templates are written as indented literals; files should not start blank.
        file.write_text(content.lstrip("\n"), encoding="utf-8")
    return root
