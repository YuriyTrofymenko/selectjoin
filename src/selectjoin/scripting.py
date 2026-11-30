"""Programmatic definitions share the file project's compiler and validation."""

import inspect
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

from sqlglot import exp

from .api import (
    Context,
    Definition,
    SelectJoinError,
    building,
    combine,
    model,
    source,
    unknown_unit,
)
from .metadata import MetadataSnapshot, TableMetadata, _snapshot_schema
from .query import Query


@dataclass(frozen=True)
class ModelSpec:
    name: str
    definition: Definition
    path: Path
    layer: str | None


class ScriptableProject:
    def _register(self, name, definition, *, path=None, layer=None):
        if definition.name is not None and definition.name != name:
            raise SelectJoinError(
                f"Declared name '{definition.name}' conflicts with registered name '{name}'."
            )
        if not isinstance(name, str) or not all(
            re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", part) for part in name.split(".")
        ):
            raise SelectJoinError("Unit names must be dot-separated Python identifiers.")
        if name in self._specs or name in self._base_units:
            raise SelectJoinError(f"Duplicate name '{name}'.")
        if layer is not None and definition.kind == "model" and layer not in self.layers:
            raise SelectJoinError(f"Unknown layer '{layer}'; define it in the project layers.")
        path = path or self.root / "<script>" / (name + ".py")
        self._specs[name] = ModelSpec(name, definition, path, layer)
        self._dirty = True
        return name

    def add_source(self, name, table, *, schema=None, grain=(), description=""):
        """Register an existing physical table; no files or database objects are created."""
        if isinstance(table, TableMetadata):
            if schema is not None:
                raise SelectJoinError(
                    "Use the snapshot's column types or pass a table name and schema."
                )
            schema = _snapshot_schema(table, self.dialect) or None
            table = table.relation_sql(self.dialect)
        # Validate identifiers/types at registration; the closure captures this input,
        # so loops do not accidentally bind every source to their final table.
        physical = Context(name, "source", self.dialect).table(table, schema=schema)

        def build():
            query = Query.from_(physical, dialect=self.dialect)
            return (
                query.select(*[exp.column(name, quoted=True) for name in schema])
                if schema
                else query
            )

        return self._register(
            name, source(build, grain=grain, description=description), layer="source"
        )

    def add_model(
        self, name, builder=None, *, upstream=None, template=None, parameters=None, **settings
    ):
        """Register build()/build(run), or an upstream + ordinary query template.

        Templates receive an ordered Relation plus **parameters. Definitions are
        evaluated on validate/inspect/compile, allowing forward references.
        """
        if template is not None:
            if builder is not None or upstream is None or not callable(template):
                raise SelectJoinError(
                    "A template requires upstream= and cannot also specify builder."
                )
            upstream = upstream.name if hasattr(upstream, "name") else upstream
            if not isinstance(upstream, str) or not upstream:
                raise SelectJoinError("Template upstream must be a registered name or Unit.")
            if parameters is not None and not isinstance(parameters, dict):
                raise SelectJoinError("Template parameters must be a dictionary.")
            arguments = dict(parameters or {})

            def builder(run):
                return template(run.query(upstream), **arguments)

        elif upstream is not None or parameters is not None:
            raise SelectJoinError("upstream/parameters require a template.")
        if isinstance(builder, Definition):
            if settings or builder.kind != "model":
                raise SelectJoinError("Pass a @model definition without additional settings.")
            definition = builder
        else:
            if isinstance(builder, (Query, exp.Query)):
                query = builder.to_expression() if isinstance(builder, Query) else builder.copy()

                def builder():
                    return query

            if not callable(builder):
                raise SelectJoinError("add_model needs a builder or template.")
            definition = model(builder, **settings)
        return self._register(name, definition, layer=definition.layer)

    @classmethod
    def from_snapshot(cls, snapshot, *, catalog=None, schema=None, names=None, root=None):
        """Import a snapshot into an in-memory project, optionally selecting one scope."""
        if not isinstance(snapshot, MetadataSnapshot):
            snapshot = MetadataSnapshot.load(snapshot)
        if names is not None and not callable(names):
            raise SelectJoinError(
                "names must be a function mapping table metadata to source names."
            )
        selected = [
            table
            for table in snapshot.tables
            if (catalog is None or table.catalog == catalog)
            and (schema is None or table.schema == schema)
        ]
        known_catalogs = {table.catalog for table in selected if table.catalog is not None}
        if snapshot.dialect == "postgres" and len(known_catalogs) > 1:
            raise SelectJoinError(
                "PostgreSQL models must use one database; select catalog= explicitly."
            )
        project = cls(root=root, dialect=snapshot.dialect)
        for table in selected:
            name = names(table) if names is not None else table.logical_name
            project.add_source(name, table)
        return project

    def sources(self):
        """Typed source metadata in dependency order, for ordinary Python loops."""
        self._ensure_validated()
        return [self.units[name] for name in self.order() if self.units[name].kind == "source"]

    def columns(self, name):
        """Output name -> SQL type, or None when the input contract is unknown."""
        self._ensure_validated()
        self.unit(name)
        values = self._analysis[name]["columns"]
        return dict(values) if values is not None else None

    def ref(self, name):
        """A scoped table reference for composing registered models in a script."""
        from .sql_api import Table

        context = Context("script", "model", self.dialect, _schema_resolver=self.columns)
        return Table(context.ref(name), self.dialect)

    def query(self, name):
        """An ordered pipeline over a registered input, with inferred fields."""
        return self.ref(name).pipeline()

    @contextmanager
    def _imports(self):
        if self._namespace is None:
            yield
            return
        from .project import _ProjectFinder

        self._package(self._namespace, self.root)
        finder = _ProjectFinder(self._namespace, self.root)
        sys.meta_path.insert(0, finder)
        try:
            yield
        finally:
            sys.meta_path.remove(finder)
            for module_name in list(sys.modules):
                if module_name == self._namespace or module_name.startswith(self._namespace + "."):
                    del sys.modules[module_name]

    def _ensure_validated(self):
        if self._dirty:
            self.validate()

    def validate(self):
        """Build and validate a complete candidate graph before replacing cached results."""
        candidate = type(self)(
            self.root,
            self.dialect,
            dict(self._base_units),
            layers=self.layers,
            model_directory=self.model_directory,
            windows=self.windows,
            full_refresh=self.full_refresh,
        )
        candidate._namespace = self._namespace
        candidate._specs = dict(self._specs)
        candidate._analysis = {}
        candidate._active = []
        candidate._dirty = False
        with candidate._imports():
            # Keep going after a failure so one run reports every broken unit. A unit
            # that only fails because something upstream failed repeats that error,
            # so identical messages are reported once.
            problems = {}
            for name in sorted(candidate._specs):
                try:
                    candidate._evaluate(name)
                except SelectJoinError as error:
                    problems.setdefault(str(error), error)
            if problems:
                raise combine(list(problems.values()))
            candidate._validate_graph()
            from .inspection import analyze

            # A final pass also checks schema conflicts across unrelated sources.
            candidate._analysis = analyze(candidate)
        for name, unit in list(candidate.units.items()):
            values = candidate._analysis[name]["columns"]
            candidate.units[name] = replace(
                unit, columns=MappingProxyType(dict(values)) if values is not None else None
            )
            unknown = [key for key in unit.column_descriptions or () if key not in (values or ())]
            if unknown and values is not None:
                from difflib import get_close_matches

                close = get_close_matches(unknown[0], values, n=1)
                hint = f" Did you mean '{close[0]}'?" if close else ""
                raise SelectJoinError(
                    f"{unit.path.relative_to(candidate.root)} ({name}): column_descriptions "
                    f"names '{unknown[0]}', which is not an output column.{hint}"
                )
            if unit.materialization == "incremental":
                if values is None or any(key not in values for key in unit.unique_key):
                    raise SelectJoinError(
                        f"{unit.path}: Incremental unique_key needs known output columns; "
                        "declare source schemas."
                    )
                if unit.window and unit.window not in candidate.windows:
                    raise SelectJoinError(
                        f"{unit.path}: Unknown incremental window '{unit.window}'."
                    )
        self.units, self._analysis = candidate.units, candidate._analysis
        self._dirty = False
        return self

    def _resolve_schema(self, name):
        # This is only invoked when fields are demanded, not for unused references.
        if name not in self._specs and name not in self.units:
            owner = self._active[-1] if self._active else "script"
            raise unknown_unit(owner, name, {*self._specs, *self.units})
        self._evaluate(name)
        return self._analysis[name]["columns"]

    def _evaluate(self, name):
        from .inspection import analyze
        from .project import Unit

        if name in self._active:
            cycle = self._active[self._active.index(name) :] + [name]
            raise SelectJoinError("Dependency cycle: " + " -> ".join(cycle))
        if name in self.units:
            if name not in self._analysis:
                self._active.append(name)
                try:
                    for dependency in self.units[name].dependencies:
                        self._evaluate(dependency)
                    self._analysis = analyze(self, names=[name], previous=self._analysis)
                finally:
                    self._active.pop()
            return
        spec = self._specs[name]
        definition = spec.definition
        context = Context(
            name,
            definition.kind,
            self.dialect,
            self._namespace,
            self.windows,
            self.full_refresh,
            _schema_resolver=self._resolve_schema,
            _project_path=self.root,
        )
        self._active.append(name)
        try:
            parameters = list(inspect.signature(definition.builder).parameters.values())
            if len(parameters) > 1 or any(
                parameter.kind
                not in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
                for parameter in parameters
            ):
                raise SelectJoinError("Export build() or build(run) with one context.")
            with building(context):
                query = definition.builder(context) if parameters else definition.builder()
            if isinstance(query, Query):
                query = query.to_expression()
            if not isinstance(query, exp.Query):
                raise SelectJoinError(
                    "build(ctx) must return a SQLGlot SELECT/set query or a Query."
                )
            query = query.copy()
            query.meta["selectjoin_model"] = name
            dependencies = self._validate_query(name, definition.kind, query)
            for dependency in sorted(dependencies):
                if dependency not in self._specs and dependency not in self.units:
                    raise unknown_unit(name, dependency, {*self._specs, *self.units} - {name})
                self._evaluate(dependency)
            self.units[name] = Unit(
                name,
                definition.kind,
                spec.path,
                query,
                frozenset(dependencies),
                definition.description,
                spec.layer,
                definition.grain,
                definition.materialization,
                definition.relation,
                definition.unique_key,
                definition.partition_by,
                definition.window,
                tuple(
                    sorted(
                        context._used_windows
                        | ({definition.window} if definition.window else set())
                    )
                ),
                column_descriptions=MappingProxyType(dict(definition.column_descriptions)),
            )
            self._analysis = analyze(self, names=[name], previous=self._analysis)
        except Exception as error:
            if isinstance(error, SelectJoinError) and error.located:
                raise  # raised for this unit or one upstream; it already says where
            file, line = spec.path.relative_to(self.root), None
            trace = error.__traceback__
            while trace:
                path = Path(trace.tb_frame.f_code.co_filename).resolve()
                if path.is_relative_to(self.root) and "src/selectjoin" not in str(path):
                    file, line = path.relative_to(self.root), trace.tb_lineno
                trace = trace.tb_next
            raise SelectJoinError.at(
                str(error), file=file, line=line, suggestion=getattr(error, "suggestion", None)
            ) from error
        finally:
            self._active.pop()

    def compile_all(self, *, layer=None, dialect=None, output=None, overwrite=False):
        """Compile models as a batch; preflight all SQL and destinations before writing."""
        if type(overwrite) is not bool:
            raise SelectJoinError("overwrite must be a boolean.")
        self._ensure_validated()
        sql = {
            unit.name: self.compile(unit.name, dialect=dialect) for unit in self.models(layer=layer)
        }
        if output is not None:
            root = Path(output).resolve()
            paths = {name: root.joinpath(*name.split(".")).with_suffix(".sql") for name in sql}
            if any(not path.resolve().is_relative_to(root) for path in paths.values()):
                raise SelectJoinError("SQL outputs must remain inside the output directory.")
            if len({path.resolve() for path in paths.values()}) != len(paths):
                raise SelectJoinError("SQL output paths must be distinct.")
            for path in paths.values():
                if path.exists() and not path.is_file():
                    raise SelectJoinError(f"SQL destination is not a file: {path}")
                if any(parent.exists() and not parent.is_dir() for parent in path.parents):
                    raise SelectJoinError(f"SQL destination has a non-directory parent: {path}")
            conflicts = [str(path) for path in paths.values() if path.exists()]
            if conflicts and not overwrite:
                raise SelectJoinError(
                    "Refusing to replace existing SQL files: " + ", ".join(conflicts)
                )
            for name, path in paths.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("w" if overwrite else "x", encoding="utf-8") as target:
                    target.write(sql[name])
        return sql
