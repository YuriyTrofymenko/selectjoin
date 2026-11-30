# SelectJoin starter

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
