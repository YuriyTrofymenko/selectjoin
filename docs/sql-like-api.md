# SQL-like authoring

SelectJoin generates SQL locally. It does not connect to a database or execute it.
The examples below use the implemented API, not the earlier conceptual sketches.
The [expression builder guide](builder.md) covers the larger function catalog,
advanced queries, parameters, and extension registry. Function helpers use literal
strings; use `table.c.column` or `fn.col("column")` for columns.

## Try it from this repository

```sh
source .venv/bin/activate
selectjoin check --project examples/layers
selectjoin compile stg_orders --project examples/layers
selectjoin compile stg_orders --local --project examples/layers
selectjoin inspect stg_orders --json --project examples/layers
selectjoin watch stg_orders --project examples/layers
```

Edit `examples/layers/components/orders.py` to change cleaning for both current
and archived orders. Edit `examples/layers/models/staging/stg_orders.py` to change
only that model. `watch` recompiles when model, component, or TOML files change.
Stop it with Ctrl+C. Generated SQL files require `--force` to overwrite.

For a separate playground, create a fresh directory:

```sh
selectjoin init /tmp/selectjoin-sql-playground --include-staging
selectjoin new order_flags --layer enrich --from stg_orders --grain order_id --project /tmp/selectjoin-sql-playground
selectjoin compile int_order_flags --project /tmp/selectjoin-sql-playground
```

`init` and `new` refuse to overwrite existing files. Choose another directory if
one already exists. `--include-staging` adds one staging model and reusable
component to the minimal starter. Use `--template layers` for the larger examples.

## A model is a header and a SQL query

```python
from selectjoin import model, select, source

@model(grain="order_id", materialization="view")
def build():
    orders = source("orders")
    return (
        select(
            orders.order_id,
            orders.customer_id,
            (orders.amount - orders.discount).as_("net_amount"),
        )
        .from_(orders)
        .where(orders.status == "completed")
    )
```

Declare `@model(name="stg_orders", ...)` to make the model name explicit and keep
it stable when files are renamed. Without `name=`, the filename supplies the name
for compatibility. Names must be dot-separated identifiers and unique across
sources and models. `models/staging/stg_orders.py` infers the staging
layer; `layer="staging"` is optional. Grain describes row identity and must refer
to output columns. It is not an executed uniqueness test.

Source definitions can use the metadata snapshot bundled by `init`:

```python
from selectjoin import snapshot_table, source

@source(name="orders")
def build():
    return snapshot_table("raw.orders", snapshot="metadata.json")
```

The snapshot supplies the physical relation, column names, order and types. Paths
are relative to the project; the snapshot dialect must match the project dialect.
This selects its known columns explicitly without reading a database. Missing or
ambiguous tables, snapshots without columns, and malformed snapshots fail clearly.
The starter snapshot is example metadata, not a discovery result from your warehouse.
Replace it with a snapshot created using `MetadataSnapshot.from_rows(...).save(...)`.

Reusable helpers use ordinary absolute imports at any model folder depth:

```python
from components.staging import trim_lowercase_and_nullify_empty_status
```

The loader resolves `components` inside the current project, including imports
between helper modules and in `checks.py`. It keeps project helpers separate from
other projects and global Python modules, and reloads them on each project load.
Relative imports remain supported. Ordinary import statements are supported;
`importlib.import_module("components...")` outside the loader follows normal Python
import rules. The same absolute imports work in a Python script beside the project.

`source("orders")` references a declared source. `ref("stg_orders")` references an
upstream unit (sources are also allowed). Source builders use `@source` and
`table("raw.orders", schema={...})` to declare physical inputs. Models cannot
access physical tables, and sources cannot reference units.

`orders.amount` is a scoped column expression. Use `orders.c["alias"]` or
`orders.c["a name"]` for unusual names or names that collide with Table methods.
Strings inside expression operators are escaped literal values. Use parentheses
and `&`, `|`, `~` for SQL boolean expressions; Python `and`/`or` are rejected.

`select()` returns an immutable `SQLQuery`. `from_`, `where`, `join`, `group_by`,
`having`, `qualify`, `order_by`, `distinct`, and `limit` describe **one SQL block**,
not Python execution order. Set operations `union`, `intersect`, and `except_`
are available. Create a named step to operate on the previous query's result:

```python
first_ten = select(orders.order_id, orders.amount).from_(orders).limit(10).cte("first_ten")
return select(first_ten.order_id).from_(first_ten).where(first_ten.amount > 100)
```

This filters the ten-row result. Without the CTE, WHERE filters before LIMIT.
Named steps expose output columns and become readable CTEs when compiled.
Step/table aliases must be simple identifiers. Repeated component step names are
resolved during compilation; they do not require a global name registry.

## Import reusable components

Components are ordinary Python functions; no registration is needed:

```python
# components/cleaning.py
from selectjoin import select

def normalize_status(status):
    return status.trim().lower()

def clean_orders(orders):
    return select(
        orders.order_id,
        normalize_status(orders.status).as_("status"),
    ).from_(orders)
```

```python
# models/staging/stg_orders.py
from selectjoin import model, source
from ...components.cleaning import clean_orders

@model(grain="order_id")
def build():
    return clean_orders(source("orders"))
```

Normal relative imports stay inside a private project namespace, so two projects
can use the same component names without sharing modules. From `models/staging/`,
three leading dots reach the project root; from `models/`, use two.
`build(run)` can also use the existing `run.component()` helper if preferred.
Do not import model Python files; reference their registered names with `ref()`.

Expression components return expressions; query components return queries. An
imported function can accept Python parameters, use loops, and be called directly
or through `query.apply(component, **parameters)`.

The bundled `latest_per_key` accepts a projected Query or named CTE:

```python
from selectjoin.components import latest_per_key

orders = source("orders")
normalized = select(
    orders.order_id, orders.updated_at, orders.amount,
).from_(orders).cte("normalized_orders")
return latest_per_key(
    normalized,
    by=[normalized.order_id],
    order_by=[normalized.updated_at.desc(), normalized.amount.desc()],
)
```

Put this inside a model builder. The actual orders recipe in `examples/layers`
uses the same pattern after cleaning. Explicit ordering is required; choose tie
breakers appropriate to your data.

`row_number().over(partition_by=[...], order_by=[...])`, `lag(column).over(...)`,
`count()`, and expression methods such as `.sum()`, `.cast()`, `.trim()`, `.as_()`,
`.is_null()`, and `.is_not_null()` are available. `qualify()` requires explicit
outputs and aliases for computed outputs. It becomes ranked/filter CTEs in both
DuckDB and PostgreSQL, retaining DISTINCT, ORDER BY, and LIMIT after filtering.

Join `relationship="many_to_one"` (and the other cardinalities) is an expectation
reported by JSON inspection as unverified. This draft does not generate or run
cardinality checks. A non-cross join requires `on=` or `using=`.

## Data presets and user recipes

Presets transform the **previous result** in call order and return a `Relation`.
They work as methods or ordinary functions from `selectjoin.presets`; for example,
`query.replace_nulls({"amount": 0})` and
`presets.replace_nulls(query, {"amount": 0})` have the same behavior.

Start with `relation("raw.orders", schema={...})` in a script, or with
`source("orders")` in a project model. Table references from `table()`, `source()`,
and `ref()` accept ordered transformations directly: `.select()`, `.where()`,
`.derive()`, `.aggregate()`, `.join()`, set operations, `.apply()`, and all presets.
Scoped column expressions and row callbacks are supported. Use `.c["select"]`
for a column whose name collides with a Table method.
`.pipeline()` remains available and converts an existing SQLQuery into ordered
operations. The separate `select(...).from_(...)` builder keeps SQL clause semantics.
`.sql(dialect="postgres")` renders standalone SQL with named CTEs.
Queries with project references require `Project.compile()` to resolve dependencies.
No database calls occur during construction or rendering.

Name meaningful intermediate results with `.named("stage_name")`:

```python
def trim_lowercase_and_nullify_empty_status(orders):
    return (
        orders.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .named("normalized_status")
    )

@model
def build():
    cleaned = trim_lowercase_and_nullify_empty_status(source("orders"))
    return cleaned.where(lambda rows: rows.c.status.is_not_null())
```

The generated SQL keeps `normalized_status` as a CTE before the filter. Named
stages preserve operation boundaries and work on Table, Query, SQLQuery and
Relation objects. Names must be simple identifiers; collisions in a compiled
graph receive deterministic suffixes. `.cte(name)` still returns a Table for
scoped column expressions in the SQL builder.

The minimal starter's `build.py` can be just:

```python
from selectjoin import build_project

if __name__ == "__main__":
    build_project(__file__, output="target/sql")
```

This script entry point loads the project beside the script, generates SQL, and
supports `--overwrite` and `--help`. It prints source SQL when no models exist.
For scripts that register models dynamically, continue using `Project.load()` or
`Project.from_snapshot()`, `add_model()`, and `compile_all()` directly.

```python
from selectjoin import relation

orders = relation("raw.orders", schema={
    "order_id": "BIGINT", "status": "VARCHAR", "amount": "DECIMAL(18, 2)",
    "updated_at": "TIMESTAMP",
})

def clean_orders(query, *, missing_status="unknown"):
    return (
        query.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .replace_nulls({"status": missing_status, "amount": 0})
        .keep_first_row_per_key(by="order_id", order_by=["updated_at DESC", "amount DESC", "status ASC"])
    )

cleaned = orders.apply(clean_orders, missing_status="unknown")
# The ordinary function call also works:
assert cleaned.sql() == clean_orders(orders, missing_status="unknown").sql()
print(cleaned.sql(dialect="postgres"))
```

Put custom recipes in `components/` and import them normally. They can accept
parameters, use loops and conditions, call other recipes, or combine SQL queries.
A function used with `.apply()` must return a Query/Relation. Built-in presets
need no registry; user functions follow the same pattern. Input queries are not
mutated, so a base query can feed several different recipes.

Column-preserving presets keep input order. Renaming is atomic, so swaps work;
colliding destination names fail. Dropping the final column fails. Casts are
strict: malformed input values can cause database errors when someone runs the
SQL. `replace_nulls` replaces SQL NULL only; strings are literals rather than SQL text.
`trim_spaces` removes leading/trailing ASCII spaces, preserving tabs, newlines and
inner spaces. `lowercase_text` and `uppercase_text` only change case, using the
engine's rules. `replace_empty_strings_with_null` replaces exactly `""`; it does
not trim, change case, or treat whitespace as empty. Compose these explicitly to
make every data change visible. None of these operations removes rows.

Compatibility names remain available: `fill_missing`, `deduplicate`,
`keep_matching`, and `exclude_matching` keep their original behavior.
`normalize_text` keeps its earlier bundle of engine-default TRIM, case conversion,
and optional empty-string-to-NULL conversion. Its engine-default trimming may
handle whitespace differently from the new explicit `trim_spaces` operation.

`keep_first_row_per_key` needs explicit key column names and ordering. NULL keys form a
partition together. Supply tie breakers to define which different row wins;
the library cannot prove that your ordering is unique. Specify `NULLS FIRST` or
`NULLS LAST` in an order expression when NULL ordering matters.

`keep_rows_matching(other, on="id")` uses EXISTS, and `exclude_rows_matching` uses NOT
EXISTS. Composite keys use `on=("id", "date")`; different key names use
`on={"customer_id": "id"}`. Ordinary SQL equality applies: NULL keys do not match,
so they are removed by keep_rows_matching and retained by exclude_rows_matching. Duplicates
on the other side never multiply the left-hand rows. Input order is not guaranteed
unless the final query explicitly orders its output.

For individual fields:

```python
metrics = orders.select(
    status=lambda row: (
        row.c.status.trim_spaces().lowercase_text()
        .replace_empty_strings_with_null().replace_nulls("unknown")
    ),
    amount_per_unit=lambda row: row.c.amount.safe_divide(2),
)
```

`safe_divide` casts the numerator to floating point to avoid integer division;
a zero or NULL denominator returns NULL. Choose explicit decimal arithmetic
when exact precision is required.

Shape-changing presets require known, unique outputs. Declared schemas and inferred
project-reference contracts supply them automatically. For unknown-schema inputs,
select fields explicitly before applying presets. Output names/types propagate
through joins, named CTEs and derived steps; duplicate outputs still require aliases.
See the [scripting guide](scripting.md) for metadata snapshots and programmatic models.

## Incremental configuration

```python
from selectjoin import Context, Incremental, model, select, source
from selectjoin.components import latest_per_key

@model(
    grain=("event_id", "occurred_at"),
    relation="analytics.events",
    materialization=Incremental(
        key=("event_id", "occurred_at"),
        strategy="merge",
        partition_by="occurred_at",
        window="daily",
    ),
)
def build(run: Context):
    events = source("events")
    batch = select(
        events.event_id, events.occurred_at, events.updated_at,
        events.event_type, events.amount,
    ).from_(events)
    if run.is_incremental:
        batch = batch.where(run.window("daily").predicate(events.occurred_at))
    incoming = batch.cte("incoming_events")
    return latest_per_key(
        incoming,
        by=[incoming.event_id, incoming.occurred_at],
        order_by=[incoming.updated_at.desc(), incoming.event_type.asc(), incoming.amount.desc()],
    )
```

`run` contains compilation settings, with no database connection. It is optional
for ordinary models. `build(ctx)` remains supported. References must be created
inside a builder, including when called indirectly by a component.

Grain describes the result; `key` identifies rows in the merge. Only `merge` is
supported. Keys must be explicit known output columns. `partition_by` and `window`
are an optional pair that bound incoming rows and target matching; the partition
column must be part of the immutable key. They **do not create physical table
partitions**. Without this pair, merge keys match across the full target.

Keep input filters in the model, where their position is visible. The source can
then serve models that need different amounts of history. Input history can need
to exceed the output period for window functions and historical joins.

```toml
# selectjoin.toml
[windows.daily]
days = 1
overlap_hours = 6
timezone = "UTC"
timestamp_type = "TIMESTAMPTZ"
```

```sh
selectjoin init /tmp/selectjoin-incremental-playground --template incremental
selectjoin check --project /tmp/selectjoin-incremental-playground --as-of 2026-10-10
selectjoin compile stg_events --project /tmp/selectjoin-incremental-playground --materialize --as-of 2026-10-10
selectjoin compile stg_events --project /tmp/selectjoin-incremental-playground --materialize --full-refresh
```

You can also use `--project examples/incremental` directly from the repo. The
pinned date selects October 8 at 18:00 through October 10 at 00:00 UTC, excluding
the end. Set exact `start` and `end` in the window for a backfill.

Ordinary compilation emits SELECT; `--materialize` emits MERGE for incremental
mode or CREATE TABLE AS for full refresh. MERGE assumes an existing target and
unique, non-null batch keys. Full refresh skips the guarded date filter but does
not replace an existing table. No SQL is executed. Immutable identity, late
arrivals outside the overlap, deletes, and schema changes need deliberate handling.

## Validation and compatibility

Declared schemas enable offline column/type validation. The compiler rejects
unknown references, out-of-scope columns, duplicate outputs, incompatible union
shapes, missing grain/merge-key columns, ungrouped aggregate outputs, and
aggregate/window functions in WHERE, JOIN ON, or GROUP BY. Validation does not
prove business correctness, actual uniqueness, or join cardinality.

The existing Query, Relation, Context, and native SQLGlot return values still
work. `selectjoin.select` now returns SQLQuery; use `native_select` or
`from sqlglot import select` when you specifically need a native expression tree.
`to_expression()` converts a query to a copied native AST. SQL strings accepted
by select/clauses are the advanced expression escape hatch; prefer scoped Python
columns for normal authoring. Pivots, temporal join helpers, and lifecycle hooks
from the conceptual discussion are not part of this implementation.
