# SelectJoin starter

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
`select("customer_id", revenue=fn.sum("amount"))` names an output column.
Import package expressions with `from selectjoin import functions as fn`.
The original SQLGlot builders (`select`, `exp`) still work for advanced SQL.
