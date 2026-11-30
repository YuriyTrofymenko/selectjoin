"""A small, offline starter with optional explicit staging logic."""

MINIMAL_FILES = {
    "selectjoin.toml": """dialect = "duckdb"
sources = "sources"
models = "models"
""",
    ".gitignore": """target/
__pycache__/
*.py[cod]
""",
    "models/__init__.py": '''"""Add model files here; use models/staging/ for staging models."""
''',
    "sources/orders.py": '''"""Read the orders table and columns from an offline snapshot."""

from selectjoin import snapshot_table, source


@source(name="orders", description="Order records from raw.orders.")
def build():
    return snapshot_table("raw.orders", snapshot="metadata.json")
''',
    "metadata.json": """{
  "version": 1,
  "dialect": "duckdb",
  "catalogs": [],
  "schemas": [{"catalog": null, "name": "raw"}],
  "tables": [{
    "name": "orders",
    "schema": "raw",
    "catalog": null,
    "kind": "BASE TABLE",
    "columns": [
      {"name": "order_id", "data_type": "BIGINT", "nullable": null, "position": 1},
      {"name": "customer_id", "data_type": "BIGINT", "nullable": null, "position": 2},
      {"name": "status", "data_type": "VARCHAR", "nullable": null, "position": 3},
      {"name": "amount", "data_type": "DECIMAL(18, 2)", "nullable": null, "position": 4},
      {"name": "ordered_at", "data_type": "TIMESTAMP", "nullable": null, "position": 5}
    ]
  }]
}
""",
    "build.py": '''"""Generate model SQL in target/sql; use --overwrite to regenerate files."""

from selectjoin import build_project

if __name__ == "__main__":
    build_project(__file__, output="target/sql")
''',
    "README.md": """# SelectJoin starter

With SelectJoin installed, run from this directory:

```sh
python build.py
selectjoin inspect orders
selectjoin compile orders
```

`metadata.json` is a bundled example snapshot of the `raw.orders` table and its
columns. Replace it with a snapshot imported from your own discovery results.
`sources/orders.py` selects that table from the snapshot and explicitly names the
source `orders`; column lists and types are read automatically. No connection,
credentials, or data are needed: the example generates SQL without executing it.

`build.py` loads this project relative to the script's location. Until you add a
model, it prints SQL for the declared source. Once models exist, it writes their
SQL to `target/sql/`. Use `python build.py --overwrite` to regenerate existing SQL.

Add a model with:

```sh
selectjoin new orders --layer staging --from orders
python build.py
```

Edit the generated model to describe its transformations. For a fresh project
with an explicit reusable cleaning component and staging model already included:

```sh
selectjoin init another_project --include-staging
```

Ordinary Python scripts can also register models dynamically using
`project.add_model(...)`, then call `project.compile_all(...)`. Models registered
only in a script are available to that script; CLI commands load model files.
""",
}

STAGING_FILES = {
    "components/staging.py": '''"""Reusable staging logic written as ordinary functions."""


def trim_lowercase_and_nullify_empty_status(orders):
    """Trim outer spaces, lowercase status, and replace empty strings with NULL."""
    return (
        orders.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .named("normalized_order_status")
    )
''',
    "models/staging/stg_orders.py": '''"""Trim and lowercase status; nullify empty strings."""

from components.staging import trim_lowercase_and_nullify_empty_status

from selectjoin import model, source


@model(name="stg_orders", layer="staging", description="Orders with normalized status values.")
def build():
    orders = source("orders")
    return trim_lowercase_and_nullify_empty_status(orders)
''',
    "README.md": """# SelectJoin starter

With SelectJoin installed, from this directory:

```sh
selectjoin check
selectjoin compile stg_orders
selectjoin inspect stg_orders
selectjoin serve
```

The flow is `raw.orders` → source `orders` → model `stg_orders`. SQL is only
generated: no database connection, credentials, or data are needed.

## The files, in the order to read them

1. `metadata.json` is an example snapshot of the physical table `raw.orders` and
   its columns. Replace it with metadata from your own warehouse.
2. `sources/orders.py` declares the source `orders` from that snapshot. Column
   names and types are read from it, so no column list is repeated in Python.
3. `components/staging.py` holds `trim_lowercase_and_nullify_empty_status(orders)`,
   an ordinary reusable function. It trims outer spaces, lowercases `status`, and
   turns empty strings into NULL. Other columns and the number of rows are kept.
4. `models/staging/stg_orders.py` picks the input with `source("orders")` and calls
   that component.

## Next

Add a model on top:

```sh
selectjoin new order_totals --layer marts --from stg_orders
selectjoin check
selectjoin compile mart_order_totals
```

Change `.lowercase_text("status")` to `.uppercase_text("status")` in the
component, compile again, and compare the SQL. `selectjoin check` validates
definitions; it does not test data.

Write every model's SQL to files with
`selectjoin compile --layer staging --output target/sql`, or run
`python build.py`, which does the same for all models from a script.

The larger example is `selectjoin init another_project --template layers`.
""",
}
