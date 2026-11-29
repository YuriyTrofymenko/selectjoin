# Script the whole modeling workflow

For discovery through multiple layers, use the complete example:

```sh
python examples/scripted/end_to_end.py --demo --output /tmp/selectjoin-end-to-end
python examples/scripted/end_to_end.py --snapshot /tmp/selectjoin-end-to-end/metadata.json --output /tmp/selectjoin-replay
```

`--demo` simulates the four discovery result sets, imports and saves a snapshot,
and generates five models across staging, combine, features, and marts. It does
not query a database. The combine recipe reconciles overlaps between the two inputs;
the example assumes both use the same immutable order identity and compatible types.

For actual PostgreSQL discovery, install psycopg 3 in your own environment, supply
the connection through `SELECTJOIN_DEMO_DSN`, and explicitly run:

```sh
python examples/scripted/end_to_end.py --discover --schema raw --output /tmp/selectjoin-live-discovery
```

That mode executes metadata SELECTs only. Generated model SQL is saved for review
and never executed. Connection values are not written to the snapshot or printed.
Discovery visibility follows the connection's permissions. `--threshold` configures
the high-value feature; `--overwrite` explicitly permits replacing generated files.
Output/snapshot writes are not a multi-file transaction, and stale model files are
not automatically removed. Keys, NULL handling, ordering, and monetary thresholds
are example business policies; change the reusable recipes to fit your data.

The smaller example remains available:

From the repository root:

```sh
python examples/scripted/workflow.py --output /tmp/selectjoin-scripted-sql
```

Choose a new output directory; the script refuses to replace existing SQL files.
No database, project config, or per-model Python files are required.

`metadata.json` is a small illustrative snapshot of declared input metadata.
`workflow.py` imports it, creates a cleaning layer with a for loop and a reusable
Python function, combines the results, and registers a grouped revenue model.
Columns and types propagate through the dependencies without repeating field lists.

The example prints a PostgreSQL discovery query but does not execute it. To use
real metadata, run the query with your own executor, import mapping rows using
`MetadataSnapshot.from_rows(...)`, and save a new snapshot. Metadata reflects the
scope and privileges of that executor. The declared order key and tie breakers
are example business decisions, not inferred constraints or verified uniqueness.
