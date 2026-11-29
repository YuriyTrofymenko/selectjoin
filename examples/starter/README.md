# SelectJoin staging starter

With SelectJoin installed, run from this directory:

```sh
python build.py
selectjoin inspect stg_orders
selectjoin deps stg_orders --upstream
selectjoin compile stg_orders
```

The flow is `raw.orders` → source `orders` → model `stg_orders`.
`python build.py` generates `target/sql/stg_orders.sql`. It generates SQL locally;
no database connection, credentials, or data are needed. Use
`python build.py --overwrite` to regenerate existing SQL files.

Read and edit the files in this order:

1. `metadata.json` is a bundled example snapshot of the physical input table and
   its columns. Replace it with metadata imported from your discovery results.
   `sources/orders.py` chooses `raw.orders` from that snapshot and explicitly
   declares the source name `orders`. No Python schema or column list is needed.
2. `components/staging.py` contains `trim_lowercase_and_nullify_empty_status(orders)`, an ordinary
   reusable function. It trims outer ASCII spaces, lowercases `status`, and turns
   empty strings into NULL. NULL stays NULL. Other columns and the number of rows are preserved.
3. `models/staging/stg_orders.py` chooses the input and calls that component.
   `name="stg_orders"` supplies the model name; `layer="staging"` declares its
   purpose. Renaming the Python file does not change the model name.
4. `build.py` calls `build_project(__file__, output="target/sql")` to load the
   project and generate SQL for every model. Paths are relative to the script,
   so it works from another directory too. The package handles command-line
   arguments, error messages, and overwrite protection.

The source's `snapshot_table("raw.orders", snapshot="metadata.json")` reads its
column names and types from the snapshot, then selects those columns explicitly.
Snapshot paths are relative to the project, not the working directory. The
snapshot dialect must match the project dialect; change both together if needed.
Missing/ambiguous tables or missing columns fail with a useful error. Table
references accept transformations directly: no `.pipeline()` conversion is needed.
Each transformation operates on the previous result. The component's
`.named("normalized_order_status")` preserves its output as a readable CTE, even
when another transformation follows it. A dependency on `orders` is recorded
automatically when the model calls `source("orders")`.

For example, `" Completed "` becomes `"completed"`, and `"   "` becomes NULL.
This example does not filter rows, fill missing values, or deduplicate records.
Add those operations explicitly when they match your data's requirements.
Tabs, newlines and inner spaces are preserved by `trim_spaces`; each operation
changes only the named column. No uniqueness assumption is made about `order_id`.

Replace `.lowercase_text("status")` with `.uppercase_text("status")`, run the build
again with `--overwrite`, and compare the generated SQL. `selectjoin check` validates
definitions and SQL compilation; it does not test live data.

Reuse the component in another model with
`from components.staging import trim_lowercase_and_nullify_empty_status`, at any model folder depth.
The same import works in a Python script beside the project. During project
loading, components resolve inside that project and reload after edits. They do
not replace another project's components or globally installed modules. No
component registration or inheritance is needed.

For scripted generation, load this project with `Project.load(...)`, register
additional models using `project.add_model(...)`, then call
`project.compile_all(...)`. Script-only models are available to that script;
CLI commands load model files. The larger example is available with
`selectjoin init another_project --template layers`.
