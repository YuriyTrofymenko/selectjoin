# A richer builder workflow

From the repository root, with SelectJoin installed:

```sh
python examples/builder/workflow.py
python examples/builder/workflow.py --dialect postgres
```

This reads the starter's illustrative metadata snapshot and registers four models:
staging, order features, monthly revenue, and a parameterized report. It uses an
ordinary reusable component with explicit trim/lowercase/empty-to-NULL steps,
a scoped typed NULL-status replacement, CASE, window frames,
LAG, filtered aggregates, and a percentile. It prints SQL and separate parameter
bindings without connecting to or executing against a database.

For your own tables, replace the example snapshot with discovered metadata. The
monetary threshold, completed status, and order identity are example policies.
`ordered_at, order_id` defines a deterministic order if order_id is unique; the
package does not verify uniqueness. NULL amounts remain NULL, and SUM ignores them.

The [builder guide](../../docs/builder.md) covers expression rules, extensions,
advanced queries, and dialect limits. Components transform queries. Registered
functions transform expressions; keep them pure because validation and compilation
can evaluate them more than once.
