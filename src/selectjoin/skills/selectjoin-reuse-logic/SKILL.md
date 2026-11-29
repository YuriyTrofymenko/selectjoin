---
name: selectjoin-reuse-logic
description: Move repeated SQL logic in a SelectJoin project into a shared component. Use when the same cleaning, filtering, or calculation appears in more than one model, or when asked to remove duplication or make models consistent.
---

# Reuse logic through a component

A component is a plain Python function in `components/` that takes a query and
returns a query. It needs no decorator and no registration.

1. Record the project's current shape, so you can prove nothing changed:

   ```bash
   selectjoin contract --output /tmp/before.json --force
   ```

2. Find the repeated logic. Read the models that share it and note the small
   differences between copies. Decide which version is correct; ask if it is
   not clear, because the copies may have drifted apart by mistake.

3. Write one function in `components/`. Give it parameters only for the
   differences that are intended, such as a column name.

4. Replace each copy with a call to the function. Import it with
   `from components.<module> import <function>`.

5. Validate:

   ```bash
   selectjoin check --json
   ```

6. Confirm the refactor changed no model's columns, types, or grain:

   ```bash
   selectjoin diff --against /tmp/before.json --json
   ```

   An empty `changes` list means every model has the same shape as before. If
   a model changed, either the copies really differed or the component is wrong.
   Say which, and do not continue silently.

Report which models now use the component and whether any copy differed.
