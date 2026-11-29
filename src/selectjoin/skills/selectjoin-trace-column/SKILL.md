---
name: selectjoin-trace-column
description: Explain where a column or number in a SelectJoin project comes from. Use when asked how a value is calculated, which source tables feed a model, or what would be affected by a change.
---

# Trace a column

Answer from the project, not from memory. Nothing here runs SQL.

1. Confirm the model and its columns:

   ```bash
   selectjoin inspect <model> --json
   ```

2. Trace the column back through every model it passes through:

   ```bash
   selectjoin lineage <model> --column <column> --direction upstream --depth 5
   ```

   `column_edges` lists each step as `from_model.from_column` to
   `to_model.to_column`. Follow the edges until `from_model` is a physical
   table such as `raw.orders`.

3. For each step where the column's name or meaning changes, read that model's
   own query to see the calculation:

   ```bash
   selectjoin compile <model> --local
   ```

4. To answer "what uses this" instead, look downstream:

   ```bash
   selectjoin deps <model> --downstream --json
   selectjoin lineage <model> --column <column> --direction downstream --depth 5
   ```

Report the path as a short chain from the raw table to the final column, and
quote the expression at each step where the value is calculated. Say so when a
model's columns are unknown because a source has no declared schema.
