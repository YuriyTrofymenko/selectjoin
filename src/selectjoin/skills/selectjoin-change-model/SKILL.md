---
name: selectjoin-change-model
description: Change an existing model in a SelectJoin project without breaking what depends on it. Use when asked to edit, rename, remove, or retype a column, or to change a model's logic or grain.
---

# Change a model safely

1. See what reads the model before touching it:

   ```bash
   selectjoin deps <name> --downstream --json
   ```

2. When a column will be renamed, removed, or retyped, trace it first:

   ```bash
   selectjoin lineage <name> --column <column>
   ```

3. Make the edit in the Python file. If the same logic lives in a component,
   change the component, not each model that uses it.

4. Validate the whole project, and repeat until it passes:

   ```bash
   selectjoin check --json
   ```

   A downstream model that used a removed column fails here.

5. Compare the project's shape with the base branch:

   ```bash
   selectjoin diff --against <base branch> --json
   ```

   Each change has a `breaking` flag. A removed column, a changed type, a
   changed grain, and a renamed table are breaking.

6. Report every breaking change to the person who asked, with the model and
   column, even when `check` passes. `check` only knows about this project;
   dashboards and other consumers read these tables too. Do not hide a breaking
   change, and do not work around it by keeping an unused column unless asked.

Never edit generated `.sql` files. Change the Python and compile again.
