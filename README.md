# SelectJoin

Write SQL models in Python, import reusable components, and compile dependencies
into a complete SQL query. This is a local Python library and CLI. It generates SQL;
it does not connect to databases or execute queries.

You can also script whole modeling workflows without per-model files: generate
metadata discovery queries, import/save a snapshot, register models in a loop,
and compile the resulting graph. Input columns and types propagate automatically.
See the [scripting guide](docs/scripting.md) and [offline script example](examples/scripted/README.md).

The expression builder includes conditions, strings, numbers, dates, aggregates,
window frames, structured values, subqueries, parameters, and scoped function
extensions. Helpers return chainable expressions; strings are literal values and
columns use `rows.c.amount` or `fn.col("amount")`. See the
[builder guide](docs/builder.md) and [richer offline workflow](examples/builder/README.md).

## Start with one staging model

Requires Python 3.11.4 or newer:

```sh
python -m pip install "git+https://github.com/YuriyTrofymenko/selectjoin.git"
selectjoin init my_project
cd my_project
selectjoin check
selectjoin compile stg_orders
```

This creates an example metadata snapshot, one declared source, one ordinary
reusable component, and one staging model. The source reads column names and types
from `metadata.json` using `snapshot_table()`. The component trims and lowercases
`status` and turns empty status strings into NULL; it preserves all rows and other
columns. No database connection or data is needed.

Add a model on top with
`selectjoin new order_totals --layer marts --from stg_orders --grain order_id`.

`selectjoin init my_project --bare` creates only the source. The larger examples
are `--template layers`, `--template shop`, and `--template incremental`. Every
starter also has a `build.py` that compiles all models from a script.

## Terminal output

In a terminal the CLI uses [Rich](https://rich.readthedocs.io): tables for `list`,
`layers`, and `inspect`, highlighted SQL from `compile`, and errors that show the
file, the message, and the suggested fix. When output is piped, captured, or run in
CI it is plain text, exactly as before, and `--json` output is never styled.
`selectjoin --plain COMMAND` forces plain output in a terminal.

## The recommended style

Every example and starter is written the same way:

```python
from selectjoin import model, ref, select


@model(grain="order_id")
def build():
    orders = ref("stg_orders")
    return (
        select(orders.order_id, (orders.amount - orders.discount).as_("net_amount"))
        .from_(orders)
        .where(orders.status == "completed")
    )
```

- `build()` takes no arguments and returns a query.
- `ref("name")` references a model, `source("name")` a source, and `table(...)`
  declares a physical table inside a source.
- Columns are attributes of the relation (`orders.amount`), so a typo is reported
  with its file and line.
- `select(...).from_(...)` describes one SQL block.

The older `build(ctx)` with `Query.from_(ctx.ref(...))` and SQL strings still works,
and is useful when a query is easier to write as text. New code and the scaffold
from `selectjoin new` use the style above.

## Try the layered example

Requires Python 3.11 or newer. From this repository:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'

selectjoin layers --project examples/layers
selectjoin list --project examples/layers
selectjoin compile mart_customer_revenue --project examples/layers
selectjoin deps mart_customer_revenue --upstream --project examples/layers
selectjoin inspect int_order_attributes --project examples/layers
selectjoin serve --project examples/layers
```

The example table names are declarations. No tables, data, or credentials are
needed to compile it. The earlier small example remains in `examples/shop`.

## Organize models by use case

| Layer | Folder under models/ | Prefix | Purpose |
| --- | --- | --- | --- |
| staging | staging/ | stg_ | Clean, rename, cast, and deduplicate one object |
| enrich | intermediate/enrich/ | int_ | Add attributes from one input table |
| combine | intermediate/combine/ | int_ | Join or union tables |
| features | intermediate/features/ | int_ | Add attributes using combined inputs |
| marts | marts/ | mart_ | Ready-to-use outputs and aggregates |

These are optional categories. Models can skip categories or use them repeatedly;
only their dependency graph determines compilation order. The example unions
current and archived orders, enriches the combined table, joins customer details,
calculates a loyalty feature, and aggregates revenue by customer.

Sources declare physical tables in `sources/`, either with `table(..., schema=...)`
or `snapshot_table("raw.orders", snapshot="metadata.json")`. Other models reference sources or
models using `ref("stg_orders")` (or the existing `ctx.ref()` API). Configured layer folders are omitted from
reference names: `models/staging/stg_orders.py` is `stg_orders`. Other nested
folders still give dotted names, such as `models/finance/revenue.py` →
`finance.revenue`. Names are unique across sources and models. Explicit
`@source(name="orders")` and `@model(name="stg_orders")` names override filename
inference and remain stable when files are renamed or reorganized.

`@model(layer="staging", grain="order_id")` makes purpose and row identity visible
inside the file. A configured folder can infer the layer, so the decorator's
`layer` is optional. Composite grains use a tuple, e.g.
`grain=("customer_id", "snapshot_at")`. Grain describes what one row represents;
it does not verify uniqueness, keys, or join cardinality. For logs, choose whether
a row is an event, a snapshot, or current entity state before deduplicating.

## Create a project or model

```sh
selectjoin init /tmp/my-selectjoin-project --template layers
cd /tmp/my-selectjoin-project
selectjoin layers
selectjoin list --layer staging
selectjoin new order_flags --layer enrich --from stg_orders --grain order_id
selectjoin compile int_order_flags
selectjoin compile --layer marts --output target/marts
selectjoin compile --all --output target/sql
```

`new` creates a starting query for you to edit, adds the prefix, and chooses its
folder. It refuses to replace existing models. Repeat `--grain` for composite
keys. `init` defaults to the minimal starter with one staging model and
component; `--bare` leaves them out. `--template layers` creates the layered example;
`--template shop` creates the earlier
five-unit example; `--template incremental` creates a bounded-event merge
playground. Use `--force` when regenerating existing SQL output files.

Without `--project`, the CLI finds the nearest `selectjoin.toml` above the current
directory. `list`, `deps`, and `layers` support `--json`.

## Write SQL-like models

The new authoring API uses familiar SQL clauses and scoped Python columns:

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

`source("orders")` references a declared source; `ref("stg_orders")` references an
upstream unit. Source builders use `@source`, `build()`, and
`table("raw.orders", schema={...})` to declare physical inputs. Models cannot use
raw tables. Use `orders.c["a name"]` for unusual names or method-name collisions.
Expression strings are escaped values; combine comparisons with parentheses and
`&`, `|`, `~` instead of Python `and`/`or`.

Clauses describe one SQL block. Use `.cte("step_name")` to create a named result
that a later query can reference. The compiler generates readable CTEs.
Ordinary models use `build()`; `build(run)` optionally receives compilation
settings. Existing `build(ctx)`, Query, and ordered Relation pipelines still work.
`selectjoin.select` now returns SQLQuery; `native_select` retains the SQLGlot
builder for callers needing native ASTs.

## Use data presets in a script or project

The presets describe common data operations and follow Python call order. Start
in a script without creating a project or importing SQLGlot:

```python
from selectjoin import relation

orders = relation("raw.orders", schema={
    "order_id": "BIGINT", "status": "VARCHAR", "amount": "DECIMAL(18, 2)",
    "updated_at": "TIMESTAMP",
})
cleaned = (
    orders.trim_spaces("status")
    .lowercase_text("status")
    .replace_empty_strings_with_null("status")
    .replace_nulls({"status": "unknown", "amount": 0})
    .keep_first_row_per_key(by="order_id", order_by=["updated_at DESC", "amount DESC", "status ASC"])
)
print(cleaned.sql(dialect="postgres"))
```

`relation()` declares an input; it never reads data. In project models, use
`source("orders")` directly and apply transformations such as
`.trim_spaces("status")`. Use `Project.compile()` or the CLI to include upstream
dependencies. `.pipeline()` remains available for existing code and for converting
a SQL query block to ordered transformations.

| Preset | Purpose |
| --- | --- |
| `rename_columns({"old": "new"})` | Rename fields, keeping other columns and their order |
| `drop_columns("temporary")` | Remove fields |
| `cast_columns({"amount": "DECIMAL(18, 2)"})` | Apply explicit, strict SQL casts |
| `trim_spaces("status")` | Remove leading/trailing ASCII spaces only |
| `lowercase_text("status")` / `uppercase_text("status")` | Change case only |
| `replace_empty_strings_with_null("status")` | Replace exactly `""` with NULL |
| `replace_nulls({"status": "unknown"})` | Replace SQL NULLs only |
| `keep_first_row_per_key(by="id", order_by=["updated_at DESC", "sequence DESC"])` | Keep the first explicitly ordered row per key |
| `keep_rows_matching(other, on="id")` | Keep records with matching keys, without multiplying rows |
| `exclude_rows_matching(other, on={"customer_id": "id"})` | Exclude records with matching keys |

Field expressions support the same explicit text operations, `.replace_nulls(value)`, and
`.safe_divide(denominator)`. See the [preset guide](docs/sql-like-api.md#data-presets-and-user-recipes)
for semantics and reusable user functions. The [presets example](examples/presets/README.md)
demonstrates a shared cleaning recipe inside a project.
Names describe individual effects; combining them is an ordinary Python component.
The earlier `normalize_text`, `fill_missing`, `deduplicate`, `keep_matching`, and
`exclude_matching` APIs retain their behavior for existing scripts.

## Reuse Python components

The layered staging models import a shared cleaning function:

```python
from selectjoin import model, source
from ...components.orders import clean_orders

@model(grain="order_id")
def build():
    return clean_orders(source("orders"))
```

`components/orders.py` uses column expressions for casts, renaming, and status
normalization, then calls the bundled `latest_per_key` with explicit ordering.
The archived staging model imports the same recipe. Components are ordinary
Python functions returning expressions or queries; they need no registration.
Relative imports keep each project's components isolated and reload after edits.
The existing `run.component("components.orders", "clean_orders")` helper is also
available when a model requests context.

For complete implemented examples, incremental configuration, validation rules,
and a separate local playground, see [SQL-like API guide](docs/sql-like-api.md).

## Apply a policy across a layer

Create `scripts/checks.py`. Select model metadata by layer, then use
ordinary Python loops, conditions, and imported helpers:

```python
from datetime import timedelta
from selectjoin import freshness

def build(project):
    for model in project.models(layer="staging"):
        yield freshness(model, column="updated_at", max_age=timedelta(hours=24))
```

Every staging model gets a named check such as `stg_orders.freshness` on the next
load. Model metadata includes `name`, `layer`, `grain`, and `dependencies`, so a
policy can skip historical archives or choose different thresholds and columns.
The bundled layered example excludes `stg_archived_orders` from its daily policy.

```sh
selectjoin checks --layer staging
selectjoin compile-checks --layer staging --output target/checks
selectjoin compile-checks stg_orders.freshness --dialect postgres
```

Each check compiles to a standalone SELECT, including its upstream model queries.
Freshness uses `MAX(column)`: a missing timestamp (empty/all-null input) or a
timestamp older than the threshold produces one failure row. Exactly the threshold
passes; future timestamps pass. It measures the newest record, not each row's age.
Use a timestamp column compatible with the database current time and timezone.
Thresholds must be positive whole seconds. Declared source schemas allow the
compiler to check column names offline; checks do not inspect database data.

Zero rows indicate success when someone eventually runs the SQL. The CLI only
generates SQL; `selectjoin check` validates/compiles definitions without testing
data. For custom rules, yield `Check(name, model_name, query, description)` with a
Query or native SELECT that returns failure rows. Use `Context(...).ref()` for its
model references, as in model builders; raw tables and write queries are rejected.
Reusable check factories can live in `components/` and be imported from
`scripts/checks.py`. A `checks.py` in the project root, where checks used to live, still
works; a project can have one or the other.

## Keep project scripts in one place

Anything that works with the whole project (an audit, a report, a custom export, a
bulk operation) goes in `scripts/`. A script is a Python file with a `run(project, ...)`
function. What it does is up to you.

```python
# scripts/data_dictionary.py
"""Write a Markdown data dictionary: every model, its grain, and its columns."""


def run(project, layer: str = "", output: str = "target/data_dictionary.md"):
    models = project.models(layer=layer or None)
    ...
```

```sh
selectjoin scripts                          # list scripts, their options and descriptions
selectjoin scripts --new audits.nulls       # create scripts/audits/nulls.py to start from
selectjoin run data_dictionary --layer marts --project examples/layers
selectjoin run data_dictionary --help       # the options this script takes
```

SelectJoin loads and validates the project, then calls `run` with it. The parameters
after `project` become command-line options: `limit: int = 20` is `--limit 20`, a `bool`
is `--dry-run` / `--no-dry-run`, `list[str]` takes several values, and a parameter
without a default is required. A script that accepts `**options` receives any other
`--name value` pairs as text. Folders group scripts (`audits/nulls.py` is `audits.nulls`),
files starting with `_` are skipped, and scripts can import the project's components
(`from ..components.orders import clean_orders`). If `run` returns an integer it becomes
the exit code. `selectjoin scripts` reads the files without running them.

Scripts use the project; they do not add models to it. One file in the folder is
different: `scripts/checks.py` holds the project's data checks. It defines `build(project)`
and is listed and compiled with `selectjoin checks` and `selectjoin compile-checks`, not
run.

## Add a future use case

Add or override a category in `selectjoin.toml`:

```toml
[layers.snapshots]
path = "intermediate/snapshots"
prefix = "int_"
description = "Historical object snapshots"
```

Then run `selectjoin new customer_history --layer snapshots --from stg_customers`.
No compiler changes or new query language are required.

## Advanced SQL and compilation

Query wraps [SQLGlot expression trees](https://sqlglot.com/sqlglot/).
The `native_select` and `exp` builders remain available, and build functions can
return native SQLGlot queries.
Use `query.to_expression()` and `Query.from_expression(tree)` for advanced SQL;
`ctx.sql(text)` parses a project-dialect SQL expression.

The default dialect is DuckDB. Change `dialect` in `selectjoin.toml`, or override
output with `selectjoin compile NAME --dialect postgres`. Query inherits the
input dialect from ctx.ref() and ctx.table(). Native builders and fn helpers
also accept a dialect for dialect-specific SQL fragments.

Each reachable upstream unit is embedded once as a CTE in dependency order.
Derived tables are lifted into named CTEs by default, with model names on
generated steps. Plain pass-through wrappers are removed. Scalar subqueries,
lateral queries, and other cases that need nesting retain their semantics.
Long identifiers receive a short hash suffix to fit PostgreSQL's name limit.
The loader rejects missing references, cycles, duplicate names, raw tables in
models, and unit references in sources. Generated names use the reserved `__sj_`
prefix. Build functions execute Python locally on every project load.

This draft supports SELECT and set queries. It does not translate arbitrary
Python computation; SQL support follows SQLGlot. Database execution, connections,
login, and hosted authoring remain deferred.

## Validate, inspect, and explore locally

Declare input schemas in source builders to catch missing columns, invalid
grains, incompatible union outputs, and some invalid aggregate types:

```python
ctx.table("raw.orders", schema={"order_id": "BIGINT", "amount": "DECIMAL(18, 2)"})
```

Schemas are Python contracts, not database discovery. Without a contract, some
columns and types remain unknown. Validation cannot prove every SQL expression
or join is correct. Column errors include model paths and, where available, the
Python expression line and a suggested spelling.

```sh
selectjoin inspect int_order_attributes --project examples/layers
selectjoin inspect int_order_attributes --json --project examples/layers
selectjoin compile int_order_attributes --local --project examples/layers
selectjoin compile mart_customer_revenue --readable --project examples/layers
selectjoin watch int_order_attributes --project examples/layers
selectjoin types --output examples/layers/components/model_types.py --project examples/layers
selectjoin serve --project examples/layers
```

`watch` prints new SQL when Python or configuration files change. Add
`--output target/model.sql` to write it instead; compilation errors preserve
the last valid file. Existing files require `--force` for the initial write.

`types` generates importable model factories with typed `.c` columns for editor
completion. For example, load a generated factory using
`ctx.component("components.model_types", "stg_orders")`, then call it with `ctx`.
Regenerate after changing model outputs. Newly derived columns can be accessed
through row callbacks; their names are not automatically added to editor types.

`serve` opens a loopback server at `http://127.0.0.1:8765`. Open that address to
search models, inspect columns and SQL, and switch between model references and
column lineage. Click **Reload project** after edits. Stop with Ctrl+C.
The graph starts with the selected model and one hop of its dependencies, capped
at 50 nodes. Choose upstream/downstream, change depth or the node limit, or click
**Expand one hop**. Click a node to make it the new focus. Use zoom buttons,
**Fit graph**, **Center model**, or Ctrl/⌘ + scroll; drag to pan. Limits also apply
to column lineage. The model list shows at most 100 matches; search to narrow it.
Upstream SQL is expanded only when you choose **With upstream queries**.

Column lineage follows values through projections and aggregates; filters and
join conditions also affect rows but are not shown as value edges.

Export the same lineage with:

```sh
selectjoin lineage mart_customer_revenue --column net_revenue --project examples/layers
```

## See breaking changes

Compare the project with an earlier version. Removed columns, changed types, changed
grains, and renamed tables are reported per model, and the command exits 1:

```bash
selectjoin diff --against main          # any git ref
selectjoin contract --output contract.json
selectjoin diff --against contract.json # or a saved contract
```

## Use with dbt

Export a project as dbt models, with `ref()` and `source()` calls, column types,
and grain tests:

```bash
selectjoin export dbt --output path/to/dbt_project
```

Or build on models dbt already owns. Declare the dbt project as a package and
reference its models as `ref("analytics.<model>")`:

```toml
[packages.analytics]
type = "dbt"
manifest = "../analytics/target/manifest.json"
```

Incremental date windows and data checks are not exported yet.

## Use with Looker

Export a LookML view per mart, with typed dimensions, time dimension groups, the
primary key from the model's grain, and column descriptions:

```bash
selectjoin export lookml --output path/to/looker_project --schema analytics
```

Describe columns on the model with
`@model(column_descriptions={"net_revenue": "Revenue after order discounts."})`.
Measures other than `count`, and explores, are not generated.

## Use with Airflow

Export a DAG with one task per model, in dependency order. Each task runs its own
SQL file and reads the tables earlier tasks built:

```bash
selectjoin export airflow --output path/to/dags --schema analytics --schedule "@daily"
```

Incremental models rebuild fully in the exported DAG, and data checks are not exported.

## Use with coding agents

Every command runs offline and never executes SQL, so an AI coding agent can edit a
project and verify the change itself:

```bash
selectjoin agents --write      # save AGENTS.md: the working loop and project rules
selectjoin check --json        # {"ok": true, ...} or an error with file and suggestion
```

Step-by-step skills for common tasks ship with the package: adding a model, changing
one safely, moving repeated logic into a component, and tracing a column.
`selectjoin skills --write` installs them into `.claude/skills/`.

`list`, `layers`, `inspect`, `deps`, `checks`, and `check` accept `--json`; `lineage`
always prints JSON. `check --json` exits 1 on failure and lists every problem it found
under `errors`, each with `file`, `line`, and `suggestion` when they are known.

## Generate materialization SQL

Models accept `materialization="view"` (default), `"table"`, `"ephemeral"`, or
`"incremental"`.
An optional `relation="analytics.customer_revenue"` sets the physical target.

```sh
selectjoin compile mart_customer_revenue --materialize --dialect postgres --project examples/layers
```

This produces CREATE VIEW or CREATE TABLE AS SQL with upstream queries embedded
as CTEs. Ephemeral models produce SELECT SQL. Plain `compile` always produces
SELECT SQL. There is no execution, replacement policy, or multi-model deployment
plan in this MVP.

## Date windows and incremental models

The runnable example in `examples/incremental` reads a bounded event batch,
deduplicates it, and generates an upsert into an existing target table.
Configure the window in `selectjoin.toml`:

```toml
[windows.daily]
days = 1
overlap_hours = 6
timezone = "UTC"
timestamp_type = "TIMESTAMPTZ"
```

`run.window("daily")` resolves the last complete calendar day in that timezone,
plus six elapsed hours before it. Bounds are inclusive at the start and exclusive
at the end. For `--as-of 2026-10-10`, this is **October 8 at 18:00 through October
10 at 00:00 UTC**. The partial current day is excluded. One compilation uses the
same bounds everywhere, including across daylight-saving transitions.

Apply the predicate in the incremental model before cleaning or deduplication,
so its source remains usable by models needing different amounts of history:

```python
@model(materialization=Incremental(key="event_id"))
def build(run):
    events = source("events")
    batch = select(events.event_id, events.occurred_at).from_(events)
    if run.is_incremental:
        batch = batch.where(run.window("daily").predicate(events.occurred_at))
    return batch
```

This small fragment illustrates filter placement. The runnable example also
keeps one row per composite merge key before materialization.

Use `timestamp_type="TIMESTAMP"` for timestamps stored as local wall time in the
configured timezone; use `TIMESTAMPTZ` for timestamps representing an instant.
The predicate compares a bare column to typed bounds. Actual partition pruning
depends on the database, table layout, and query optimizer.

`run.is_incremental` describes this compilation's mode; it does not check whether
a destination exists. `--full-refresh` makes it false for every builder, so filters guarded
this way are omitted. Other filters remain in place.

An incremental model groups its settings in an `Incremental` object (import it
from `selectjoin`). The older string materialization and `unique_key` arguments
remain supported:

```python
@model(
    relation="analytics.events",
    grain=("event_id", "occurred_at"),
    materialization=Incremental(
        key=("event_id", "occurred_at"),
        strategy="merge",
        partition_by="occurred_at",
        window="daily",
    ),
)
def build(run):
    # Return one row per merge key; see the example's latest_per_key recipe.
    ...
```

`--materialize` produces **MERGE**, updating existing keys and inserting new ones.
This supports replaying overlapping batches when input keys are unique and
non-null. The optional `partition_by`/`window` pair bounds the incoming rows and
target match predicate to the same window. The partition column must be part of
the immutable merge key, so target pruning cannot hide a matching identity from
the batch. These settings do not create physical table partitions. Without this
pair, key matching can scan the full target.

```sh
selectjoin check --project examples/incremental --as-of 2026-10-10
selectjoin compile stg_events --project examples/incremental --as-of 2026-10-10
selectjoin compile stg_events --materialize --project examples/incremental --as-of 2026-10-10
selectjoin compile stg_events --materialize --full-refresh --project examples/incremental
selectjoin serve --project examples/incremental --as-of 2026-10-10
```

The full-refresh command generates a full-history **CREATE TABLE AS** for initial
creation or manual rebuilding. It does not automatically replace an existing
table. Normal merge SQL assumes the target already exists. Generation supports
DuckDB and PostgreSQL MERGE syntax; other incremental dialects report an error.

For a backfill, set both `start` and `end` in the window config. These exact bounds
override `days` and overlap. `--as-of` pins relative windows for repeatable runs;
without it, compilation uses the current time.

Overlap only covers late data inside the selected range. Use explicit backfills
for older arrivals. This strategy does not handle deletes, key changes, persisted
watermarks, or automatic schema changes. Windowed rows also cannot safely replace
all-history totals: keep aggregates partitioned at the replacement grain, or
recompute the full totals. These are generated scripts for review; the CLI never
executes them or verifies actual data uniqueness.

## Check and package locally

```sh
selectjoin check --project examples/layers
python -m pytest -q
ruff check src tests examples
python -m build
```

Use `selectjoin --debug check` for a traceback. `python -m selectjoin` is also
supported. The starter is bundled in the wheel; building does not publish it.

## Security

SelectJoin never connects to a database and reads no credentials. Loading a project
imports its Python files, as running any Python project does, so only run it on
projects you trust. `selectjoin serve` listens on `127.0.0.1` only. To report a
vulnerability, see [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).
