# Python expressions and SQL queries

SelectJoin builds SQL expressions and queries with Python objects. Ordinary Python
functions and loops compose those objects; their bodies do not run for each row.
SQL executes only when you pass generated SQL to your own executor.

## One expression type, three explicit inputs

```python
from selectjoin import select, relation, case, rows_between
from selectjoin import functions as fn

orders = relation("raw.orders", schema={
    "id": "BIGINT", "amount": "DECIMAL(18, 2)", "status": "TEXT",
    "customer_id": "BIGINT", "ordered_at": "TIMESTAMP", "payload": "JSON",
})
amount = orders.c.amount              # scoped column on a table, unqualified on a pipeline
amount = fn.col("amount")            # an explicit column
threshold = fn.lit(100)               # a value, safely escaped
advanced = fn.raw("amount * 0.95")    # intentional SQL expression escape hatch

query = orders.select(
    "id",
    amount=amount,
    label=case().when(amount >= threshold, "large").otherwise("regular"),
    discounted=amount * 0.95,
)
print(query.sql(dialect="duckdb"))
```

Every expression helper returns `Expr`, so results support `.cast()`, `.as_()`,
operators, and other methods. Python strings **inside expressions** are literal
values: `fn.lower("status")` means `LOWER('status')`; use
`fn.lower(orders.c.status)` or `fn.lower(fn.col("status"))` for a column.
`select("id")`, `aggregate(by="id")`, window keys, and string order keys are
column positions, so their strings continue to mean columns. The lower-level
SQL-clause API also retains its existing SQL-text arguments in named projections
and `Query.derive`/`aggregate`; wrap literal projections with `fn.lit(...)` and
prefer `Expr` or `fn.raw()` to make intent explicit across APIs.

The earlier parsed-string helpers are available through `fn.legacy`:
`fn.legacy.sum("amount")` preserves the earlier meaning. Migrate to
`fn.sum(fn.col("amount"))` or `fn.sum(rows.c.amount)`. Root `sql()`, `column()`,
`literal()`, `exp`, and `native_select()` remain native SQLGlot escape hatches.

## Expressions

| Need | Functional API |
| --- | --- |
| Values and identifiers | `col`, `lit`, `raw`, `param`, `call` |
| Conditions | `case().when(...).otherwise(...)`, `if_else` |
| NULLs and casts | `coalesce`, `nullif`, `null_safe_eq`, `cast`, `try_cast`, `safe_divide` |
| Strings | `lower`, `upper`, `trim`, `length`, `concat`, `substring`, `replace`, `contains`, `split`, `lpad`, `rpad` |
| Regular expressions | `regex_like`, `regex_replace`, `regex_extract` |
| Numbers | `abs`, `round`, `ceil`, `floor`, `sqrt`, `ln`, `log`, `power`, `greatest`, `least` |
| Dates and timestamps | `date_trunc`, `extract`, `date_add`, `timestamp_add`, `date_diff`, `timestamp_diff`, `parse_date`, `parse_timestamp`, `format_date`, `at_timezone` |
| Aggregates | `sum`, `avg`/`mean`, `min`, `max`, `count`, `sum_if`, `count_if`, `array_agg`, `string_agg`, `percentile`, `median`, `stddev`, `variance`, `bool_and`, `bool_or` |
| Window functions | `row_number`, `rank`, `dense_rank`, `percent_rank`, `cume_dist`, `lag`, `lead`, `first_value`, `last_value`, `nth_value`, `ntile` |
| Structured values | `array`, `array_get`, `array_length`, `array_contains`, `array_concat`, `struct`, `struct_field`, `json_get` |

`Expr` supports arithmetic `+ - * / % **`, unary `-`/`abs`, comparisons,
boolean `& | ~`, `.isin()`, `.notin()`, `.between()`, `.like()`, `.ilike()`,
`.is_null()`, `.is_not_null()`, `.null_safe_eq()`, `.asc()`, `.desc()`, and
`.safe_divide()`. Common functions also have expression methods, for example
`rows.c.status.trim_spaces().lowercase_text()`, `rows.c.amount.sum()`, and `rows.c.payload.json_get("$.id")`.
Use parentheses around boolean comparisons. Python `and`, `or`, chained
comparisons, and `if expression:` cannot express SQL conditions; use CASE instead.

Important semantics:

- Explicit text helpers each perform one operation: `trim_spaces` removes outer
  ASCII spaces only; `lowercase_text`/`uppercase_text` only change case;
  `replace_empty_strings_with_null` replaces exactly `""`; `replace_nulls` replaces
  only SQL NULL. They work on fields and as column presets on tables/queries.
  Familiar SQL helpers such as `trim`, `lower`, `upper`, `nullif`, and `coalesce`
  remain available; `trim` retains engine-default trimming behavior.

- `safe_divide` casts its numerator to floating point and returns NULL for a zero
  denominator. SQL NULLs propagate through arithmetic and ordinary comparisons.
- `count()` counts rows; `count(column)` counts non-NULL values. `count_if` returns
  zero on empty input. `sum_if` supplies zero for non-matching rows; filtered SUM
  can return NULL when no rows qualify.
- `concat` casts inputs to text and propagates NULL. `greatest` and `least` ignore
  NULL inputs on the primary PostgreSQL/DuckDB targets (all NULL inputs yield NULL).
- `substring` uses SQL's one-based positions. `array_get` uses zero-based indexes
  and adjusts for the target dialect. Negative literal indexes are rejected.
  `safe=True` requests safe access where supported; out-of-bounds behavior for
  dynamic indexes and other engines follows the target engine.
- `regex_like` searches for a match; `regex_replace` replaces all matches.
  `regex_extract(..., group=0)` extracts the whole match; a positive group selects
  that capture. On PostgreSQL/DuckDB, no match yields an empty string and NULL
  input/pattern yields NULL. PostgreSQL extraction requires PostgreSQL 15+.
  Regex syntax still follows each engine's supported regex language.
- `date_add(value, amount, unit="day")` returns DATE; `timestamp_add` uses
  TIMESTAMP. Normalize timezone semantics with `at_timezone` when necessary.
  Date differences are `end - start`: years/months/quarters count calendar
  boundaries, days subtract dates, weeks truncate day differences toward zero.
  Timestamp differences for hour through microsecond truncate endpoints to that
  precision before subtracting, so they count precision boundaries. Date units
  use `date_diff` semantics. Parsing/formatting helpers use strftime-style formats.
- JSON paths must be string literals such as `"$.customer.id"`. `scalar=True`
  requests text extraction. PostgreSQL inputs are cast to JSON so JSON, JSONB and
  valid JSON text use the same extraction functions. Named structs require an engine with named struct
  constructors; PostgreSQL is rejected. NULLs, JSON null, and missing paths retain
  the engine's JSON semantics.

## Aggregates and windows

```python
summary = orders.aggregate(
    revenue=fn.sum(orders.c.amount),
    paid_revenue=fn.sum(orders.c.amount, where=orders.c.amount > 0),
    unique_amounts=fn.count(orders.c.amount, distinct=True),
    median_amount=fn.percentile(orders.c.amount, 0.5),
)

running = orders.derive(
    running_total=fn.sum(orders.c.amount).over(
        order_by=orders.c.id,
        frame=rows_between(),
    ),
    previous_amount=fn.lag(orders.c.amount, default=0).over(order_by=orders.c.id),
)
```

`filter_where(predicate)` can also filter an aggregate. Apply it before `.over()`.
Frames are explicit: `rows_between(-2, 0)` includes two preceding rows through the
current row; `rows_between(None, None)` spans the whole partition. `None` means
unbounded, zero means current row, negative offsets mean preceding, positive mean
following. `range_between` and `groups_between` use the same bounds. SQL default
frames apply if omitted. RANGE/GROUPS support and legal ordering types depend on
the engine. Stable row-based results require deterministic ordering/tie breakers.

Share a named window within a single SQL block:

```python
query = (
    select(
        "id",
        running=fn.sum(fn.col("amount")).over(window="running"),
        previous=fn.lag(fn.col("amount")).over(window="running"),
    )
    .from_("raw.orders")
    .named_window("running", order_by="id", frame=rows_between())
)
```

Named windows must be declared on the same SELECT block. PostgreSQL rejects
DISTINCT window aggregates and ordered-set window aggregates such as percentiles;
those helpers work as ordinary grouped aggregates.

## Subqueries and advanced relations

`query.scalar()` embeds a one-column query as a value. It validates the known
column count, but the engine enforces at most one row. `query.exists()` and
`query.not_exists()` are predicates. `.isin(query)` accepts a one-column query;
`.isin([])` is false and `.notin([])` is true. SQL's NULL rules for IN still apply.

```python
minimum = select(value=fn.avg(fn.col("amount"))).from_("raw.orders")
query = orders.where(orders.c.amount > minimum.scalar()).order_by("id").offset(10).limit(20)
```

SQLQuery supports `.rollup("status")`, `.cube("status")`, and
`.grouping_sets(("status",), ())` to declare aggregate grouping sets.
`Query`/`SQLQuery` describe one SQL block; `Relation`/direct Table transforms
operate on the previous result and use `aggregate(by=..., **metrics)`.
Use `.cte("step_name")` for a scoped table or `.named("step_name")` to continue
ordered transformations with a meaningful CTE name.

```python
query = select("status", total=fn.sum(fn.col("amount"))).from_("raw.orders").rollup("status")
pivoted = select("status", "amount").from_("raw.orders").pivot(
    by="status", values=["completed", "cancelled"], revenue=fn.sum(fn.col("amount")),
)
long_form = select("a", "b").from_("wide_table").unpivot("a", "b", value="amount", name="metric")
```

PIVOT values are explicit so generation does not require discovering data. Pivot
output names follow the engine; inspect `.schema` or select explicit names before
using the result downstream. PIVOT/UNPIVOT target DuckDB and are rejected for
PostgreSQL/SQLite. UNPIVOT excludes NULLs unless `include_nulls=True`.
DuckDB pivot metrics must be direct aggregates. Filtered pivot aggregates are
rejected because [DuckDB ignores their FILTER clauses](https://duckdb.org/docs/current/sql/statements/pivot).
Filter the input first, or use conditional aggregate arguments; compute arithmetic
over aggregate results after pivoting.

`unnest(fn.array(1, 2), alias="items", column="value")` returns a relation for
`select("value").from_(...)`; `ordinality=True` adds `ordinality` when supported.
`.join_lateral(query, alias="extra", how="left", on=...)` builds a lateral join.
For correlated queries, use explicit scoped table aliases. Ordered Relation joins
also accept a callback receiving the left input table:

```python
joined = orders.join_lateral(
    lambda left: select(doubled=left.c.amount * 2), alias="extra", how="left",
)
```

Ordinary model dependencies remain acyclic. Recursive SQL is an explicit local
query operation with a seed and a recursive step, not a circular model dependency:

```python
from selectjoin import recursive_cte

numbers = recursive_cte(
    "numbers", select(n=1),
    lambda current: select(n=current.n + 1).from_(current).where(current.n < 10),
)
```

The default is UNION ALL; `distinct=True` requests UNION. Seeds require known
selected columns, and seed/step column counts must match. You define termination,
compatible output shapes/types, and recursion limits appropriate to your engine.

## Parameterized SQL

```python
query = orders.where(orders.c.amount >= fn.param("minimum", dtype="DECIMAL(18, 2)"))
compiled = query.compile(parameters={"minimum": 100}, dialect="duckdb")
# Your executor receives compiled.sql and compiled.parameters separately.
```

`Project.compile_parameters("model", {"minimum": 100})` does the same for a whole
dependency graph. Missing and unexpected parameter names raise errors. Values are
never interpolated into SQL. DuckDB emits `$name`, PostgreSQL `%(name)s`, SQLite
`:name`; bind using a driver supporting that style (PostgreSQL's style is suitable
for psycopg). `CompiledSQL` holds SQL, a copied binding mapping, and the dialect;
its repr omits parameter values. Parameter types are optional explicit casts.
Do not confuse these runtime value bindings with Python component configuration.

## Extend expressions with a scoped function registry

```python
from selectjoin import FunctionRegistry

functions = FunctionRegistry().register(
    "replace_null_status_with_unknown",
    lambda value: value.replace_nulls("unknown"),
    arity=1,
    returns="TEXT",
)
query = orders.derive(status_label=functions.replace_null_status_with_unknown(fn.col("status")))
```

Each registry is independent, so plugins can expose their own functions without
global monkey patches. `register` accepts `arity` or `min_args`/`max_args`, optional
`returns`, `aggregate=True`, and `dialects={"postgres": builder, "duckdb": builder}`.
Dialect-specific builders override the fallback builder at compilation time.
An explicitly declared return type adds a SQL cast and gives downstream models a
known output type. Without it, normal expression type inference applies.

Builders receive Expr arguments and must return scalar/aggregate expressions
using those arguments. They cannot introduce unrelated columns, queries, tables,
or windows. Aggregate builders must declare `aggregate=True`. Chained registries
are supported, with recursion detection. Keep builders pure and deterministic.

Omit the builder to register a native engine/UDF call, e.g.
`functions.register("analytics.score", arity=2, returns="DOUBLE")` and
`functions.call("analytics.score", a, b)`. The database function must already
exist; SelectJoin never installs it. `fn.call` is an untyped native function escape
hatch without registry arity checks. Components remain ordinary functions for
query/model transformations. A registry is a function-extension mechanism, not
a plugin installer or hooks framework for every package object.

## What is verified and what remains

The suite executes core expressions, filtered aggregates, windows, subqueries,
parameters and recursive SELECTs using SQLite and inline SELECT fixtures. It
checks parsing/generation of the richer syntax for PostgreSQL and DuckDB, plus
model validation and output propagation. These are not live PostgreSQL/DuckDB
conformance tests. Warehouse runtime behavior and performance remain unverified.
Function type inference can approximate engine return types: for example, SQLGlot
infers COUNT as INT on the primary targets. Cast to BIGINT if that exact downstream
contract matters, as the workflow example does. Unknown UDF types need a registered
return type or an explicit cast. Parsed timestamps also retain engine timezone
semantics; normalize/cast when a shared type contract is required.

Known unsupported constructs raise errors, and SQLGlot is configured to raise
on unsupported generation. For example, PostgreSQL TRY_CAST is rejected rather
than silently becoming an ordinary CAST. SQLGlot parsing is not an engine execution
guarantee: function signatures, extension functions, collations, timezones, JSON
semantics and engine/version limits still require execution tests on your target.
Other SQLGlot dialects can generate SQL, but do not have the same coverage.

For a complete scripted example, run [the builder workflow](../examples/builder/README.md).
Further library work includes wider engine execution coverage, richer Python type
annotations/IDE guidance, additional function overloads and structured operators,
and broader plugin hooks. Arbitrary Python row functions are not translated to SQL.
