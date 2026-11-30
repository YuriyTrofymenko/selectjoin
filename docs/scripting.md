# Script data modeling

SelectJoin supports both Python model files and fully programmatic projects.
The same dependency compiler, column validation, inspection, lineage and
materialization generation apply to both. Construction and compilation do not
connect to databases or execute SQL.

## Build a project with loops and reusable functions

```python
from selectjoin import MetadataSnapshot, Project

def clean_orders(rows, *, missing_status="unknown"):
    return (
        rows.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .replace_nulls({"status": missing_status, "amount": 0})
        .keep_first_row_per_key(by="order_id", order_by=["updated_at DESC", "amount DESC", "status ASC"])
    )

snapshot = MetadataSnapshot.load("metadata.json")
project = Project.from_snapshot(snapshot, names=lambda table: table.name)

for input_table in project.sources():
    project.add_model(
        f"clean.{input_table.name}",
        upstream=input_table,
        template=clean_orders,
        parameters={"missing_status": "unknown"},
        layer="staging",
        grain="order_id",
    )

project.add_model(
    "summary",
    lambda run: run.query("clean.orders").aggregate(
        by="status", revenue=lambda row: row.c.amount.sum(),
    ),
    layer="marts",
    grain="status",
)

sql_by_name = project.compile_all(output="target/sql")
print(project.columns("summary"))
print(project.inspect("summary", include_expanded=False))
```

This template expects order-shaped inputs; select matching tables or choose
different templates using ordinary Python conditions. Categories do not prescribe
a fixed sequence: any model can reuse any upstream source or model without a cycle.
No project configuration, per-model files, template registry, or inheritance is
required. The [scripted example](../examples/scripted/README.md) is runnable offline.

## Scripts inside a file-based project

A project with model files keeps its own scripts in `scripts/`. Each file defines
`run(project, ...)`; `selectjoin run NAME` loads the project and calls it, and the other
parameters become command-line options. `selectjoin scripts` lists them. See
[Keep project scripts in one place](../README.md#keep-project-scripts-in-one-place).

## Declare inputs without a snapshot

```python
from selectjoin import Project, ref

project = Project(dialect="duckdb")
project.add_source("orders", "raw.orders", schema={"order_id": "BIGINT", "amount": "DOUBLE"})
project.add_model("positive_orders", lambda: ref("orders").where(
    lambda row: row.c.amount > 0
))
```

`add_source(name, table, schema=..., grain=..., description=...)` registers an
existing physical table; it creates no database objects or files.
`add_model(name, builder, **settings)` accepts `build()` or `build(run)`, a decorated
`@model` definition, or an already constructed query. Settings match `@model`,
including materialization and target relation. Decorated definitions keep their
settings and cannot be combined with extra settings in the registration call.

File builders may declare `@model(name="stg_orders")` and `@source(name="orders")`;
these names take precedence over filenames. Programmatic registration still
supplies a name explicitly; a decorated builder's declared name must agree with
the registration name. Helpers in loaded projects may use
`from components.staging import ...` without relative-import dots.

`add_model(name, upstream=..., template=..., parameters=..., **settings)` invokes
an ordinary Python function with an ordered input Relation and keyword arguments.
The upstream can be a registered name or a Unit from `sources()`/`models()`.
Each loop iteration captures its own upstream and parameter dictionary.

Models may be registered before their upstreams. Builders are deferred until
validation or compilation. `project.query(name)` and `project.ref(name)` also
allow direct script composition once their referenced graph is valid.

Names are explicit, unique, dot-separated identifiers. `layer=` classifies a model;
it does not add a naming prefix. Duplicate registration fails. Re-run the script
with a fresh Project to regenerate definitions. `validate()` explicitly rebuilds
builders if their external configuration has changed. Python builders and templates
run locally; keep them free of unintended side effects.

`Project.load(path)` remains supported. Script registrations can extend that
loaded project; reload from disk to pick up file edits.

## Generate discovery queries

```python
from selectjoin import metadata

print(metadata.catalogs(dialect="postgres").sql())
print(metadata.schemas(dialect="postgres").sql())
print(metadata.tables(schema="raw", dialect="postgres").sql())
print(metadata.columns(schema="raw", table="orders", dialect="postgres").sql())
```

These are SELECT query objects; filtering values are escaped SQL literals. Their
column names are normalized:

| Query | Result columns |
| --- | --- |
| catalogs | catalog_name |
| schemas | catalog_name, schema_name |
| tables | catalog_name, schema_name, table_name, table_type |
| columns | catalog_name, schema_name, table_name, column_name, data_type, is_nullable, ordinal_position |

Initially, metadata generation supports PostgreSQL and DuckDB. A metadata query
cannot be rendered into a different dialect; construct a query for that engine.
PostgreSQL schemas, tables, and columns are scoped to the connected database and
the executing user's visibility. `catalog=` filters that scope; it does not switch
connections. Its catalog listing returns cluster databases allowing connections,
which does not guarantee that the user can connect to them. DuckDB catalog listing
returns non-internal attached databases in the executing session. Catalog/schema
filters do not attach databases or change session state.

Column queries preserve full declared types, including numeric precision and
arrays. PostgreSQL combines privilege-aware information-schema visibility with
`pg_catalog.format_type`; DuckDB uses its native metadata function. See the
[PostgreSQL columns reference](https://www.postgresql.org/docs/current/infoschema-columns.html)
and [DuckDB metadata reference](https://duckdb.org/docs/current/sql/meta/duckdb_table_functions).

SelectJoin has no built-in executor. Supply result rows from your own driver,
connector, export, or fixture. Generating SQL alone cannot discover live objects.

## Import and save snapshots

```python
from selectjoin import MetadataSnapshot

# These variables are mapping rows returned by a user-provided executor.
snapshot = MetadataSnapshot.from_rows(
    dialect="postgres",
    catalogs=catalog_rows,
    schemas=schema_rows,
    tables=table_rows,
    columns=column_rows,
)
snapshot.save("metadata.json")
restored = MetadataSnapshot.load("metadata.json")
```

Any collection can be omitted. A columns-only import retains table identities
but records unknown table kinds. A tables-only import retains objects whose
columns are unknown. Empty schemas/catalogs can be retained through their own rows.
An empty discovery result means no objects were returned in that scope; it does
not prove that the database is empty.

Version 1 JSON stores catalog/schema/table identities, table kind, ordered column
names, full types, known nullability, and positions. Unknown nullability is `null`.
Unknown versions, conflicting identities, duplicate columns/positions, and malformed
fields are rejected. `to_dict()`/`from_dict()` support in-memory serialization too.
Snapshots contain metadata, not credentials, connection strings, or row data.
Vendor-specific types are preserved verbatim in the snapshot. If SQLGlot cannot
interpret a type, imported column inference uses `UNKNOWN` rather than guessing.
Saving refuses existing files unless `overwrite=True` is explicitly supplied.

`Project.from_snapshot(snapshot_or_path, catalog=..., schema=..., names=...)`
imports selected tables as sources. Default source names include catalog and
schema, with deterministic escaping of unusual identifiers; inspect `sources()`
to see them. The optional naming function can shorten names; collisions fail.
PostgreSQL imports must select at most one known database. Its catalog is preserved
in metadata/names but omitted from physical relation SQL, because cross-database
table references are not supported by this workflow.

## Automatic columns and compilation

References resolve upstream contracts during model building, including forward
references. Table references accept transformations directly without `.pipeline()`
or repeated field lists for known inputs. `.pipeline()` remains compatible with
existing code. `.named("stage")` preserves a meaningful CTE boundary in generated SQL.
Names and types propagate through projections, cleaning, casts, derivations,
aggregates, set operations, named CTEs and joins. Duplicate outputs still require
explicit aliases; no automatic name guessing occurs.

`project.columns(name)` and source/model `Unit.columns` expose inferred output
types. Query/Table `.schema` provides the same contract during construction.
An unknown output shape is `None`; known names with unresolved types use `UNKNOWN`.
Unknown inputs still need explicit selections/contracts before shape-dependent
presets. Editor autocomplete is not automatically generated by runtime propagation;
the existing `selectjoin types` command remains available for file projects.

`validate()` builds a candidate graph, rejects invalid references/cycles/columns,
and retains the previous compiled graph if validation fails. `compile_all()`
returns a name-to-SQL dictionary, optionally filtered by layer or rendered in a
destination dialect. With `output=...`, dotted names create nested SQL paths.
All queries and destination conflicts are checked before writing; existing outputs
require `overwrite=True`. File writes are not a multi-file transaction if an I/O
failure occurs after preflight. Compilation emits SQL without executing it.

This milestone does not infer business grain, prove data uniqueness/cardinality,
discover constraints/comments, refresh live snapshots, or add database adapters.
