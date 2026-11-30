---
name: selectjoin-add-model
description: Add a new model to a SelectJoin project. Use when asked to create a model, table, view, or transformation in a project that has a selectjoin.toml.
---

# Add a model

SelectJoin compiles Python model files into SQL. It never connects to a database,
so no command here needs credentials. Commands do import the project's Python files.

1. Find the model to build on and the layer the new one belongs to:

   ```bash
   selectjoin list --json
   selectjoin layers --json
   ```

2. Look for logic to reuse before writing any. Read the files in `components/`
   and the models closest to the new one. If a component already does part of
   the work, import it instead of writing the logic again.

3. Scaffold the file. Do not create it by hand:

   ```bash
   selectjoin new <name> --layer <layer> --from <upstream> --grain <column>
   ```

   This adds the layer's prefix, picks the folder, and writes a starting query.
   Repeat `--grain` for a composite key.

4. Edit the generated file. Reference other units only with `ref("name")` or
   `source("name")`. Never write a physical table name in a model.

5. Validate, and repeat until it passes:

   ```bash
   selectjoin check --json
   ```

   On failure, `error.file` and `error.suggestion` say where to look.

6. Read the result and confirm the columns are what was asked for:

   ```bash
   selectjoin inspect <name> --json
   selectjoin compile <name> --local
   ```

Report the model's name, its grain, its output columns, and the models it reads.
