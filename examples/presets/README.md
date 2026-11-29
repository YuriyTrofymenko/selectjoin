# Reusable data presets

```sh
selectjoin check --project examples/presets
selectjoin compile eligible_orders --project examples/presets
selectjoin compile eligible_orders --dialect postgres --project examples/presets
```

No database is needed. Sources declare table names and schemas for compilation.

`components/cleaning.py` explicitly trims status spaces, lowercases text, replaces
empty strings with NULL, replaces NULLs with defaults, and keeps the first ordered
row per order key. A model imports
it and calls `.apply(clean_orders, missing_status="unknown")`. Calling
`clean_orders(orders, missing_status="unknown")` directly works too. Use the same
recipe for any other input with the same output columns.

`eligible_orders` keeps orders whose customer exists in the customer source.
Repeated customer keys never multiply orders. NULL customer keys do not match.
Use `.exclude_rows_matching(...)` to retain unmatched orders, including NULL keys.

Presets operate on each previous result in call order. Schema-dependent presets
need known outputs: declared schemas propagate through source()/ref() so
`.pipeline()` needs no repeated field list. Unknown inputs need explicit selection.
Keys and tie breakers are explicit; actual data uniqueness is not verified.
