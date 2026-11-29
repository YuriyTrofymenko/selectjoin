# Local lineage explorer

The explorer serves developers working on a local SelectJoin project. Its main
workflow is finding a model, tracing its model or column inputs, and inspecting
the SQL before using it elsewhere. It opens from `selectjoin serve`, reads the
current project, and reloads explicitly after edits.

Use a readable light UI with restrained green accents, consistent controls,
keyboard-accessible graph nodes, and useful schema/SQL summaries. Keep large
graphs scrollable inside their panel and collapse the model list on mobile.
Start with one hop around the selected model and cap visible nodes. Let users
expand by depth/direction, refocus by selecting a node, zoom, fit, center, and pan.
Cap model-list results and fetch expanded upstream SQL only when requested.
Reuse the original `assets/SelectJoin Logo.svg` in the header. Its packaged copy
is `src/selectjoin/logo.svg`, served locally with the viewer.
Show missing schemas and compilation failures in context, retain the last
useful view, and offer Reload project to recover after correcting Python code.

The tool binds only to loopback. It has no login, database connection, query
execution, or hosted authoring. Column edges describe value dependencies, not
every row dependency caused by filters and join predicates.
