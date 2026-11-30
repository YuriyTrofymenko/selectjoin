"""Load Python units, validate their DAG, and emit self-contained queries."""

import builtins
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import keyword
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import ModuleType

from sqlglot import Dialect, exp
from sqlglot.errors import ErrorLevel
from sqlglot.optimizer.scope import traverse_scope

from .api import Definition, SelectJoinError, closest, combine, reference_name, unknown_unit
from .checks import Check
from .layers import Layer, layer_for_file, load_layers
from .query import Query
from .scripting import ScriptableProject

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class _SourceLoader(importlib.machinery.SourceFileLoader):
    def __init__(self, fullname, path, namespace):
        super().__init__(fullname, path)
        self.namespace = namespace

    def exec_module(self, module):
        def project_import(name, globals=None, locals=None, fromlist=(), level=0):
            if level == 0 and (name == "components" or name.startswith("components.")):
                result = builtins.__import__(
                    f"{self.namespace}.{name}", globals, locals, fromlist, level
                )
                return result if fromlist else sys.modules[self.namespace + ".components"]
            return builtins.__import__(name, globals, locals, fromlist, level)

        # Only project modules see this import function; global imports/caches stay intact.
        module.__dict__["__builtins__"] = {**vars(builtins), "__import__": project_import}
        super().exec_module(module)

    def get_code(self, fullname):
        # Recompilation must see edits even when timestamp and file size match.
        return self.source_to_code(self.get_data(self.path), self.path)


class _ProjectFinder(importlib.abc.MetaPathFinder):
    def __init__(self, namespace, root):
        self.namespace, self.root = namespace, root

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(self.namespace + "."):
            return None
        relative = fullname[len(self.namespace) + 1 :].split(".")
        location = self.root.joinpath(*relative)
        file = location / "__init__.py" if location.is_dir() else location.with_suffix(".py")
        if file.is_file():
            loader = _SourceLoader(fullname, str(file), self.namespace)
            return importlib.util.spec_from_file_location(fullname, file, loader=loader)
        if location.is_dir():
            spec = importlib.machinery.ModuleSpec(fullname, loader=None, is_package=True)
            spec.submodule_search_locations = [str(location)]
            return spec
        return None


@dataclass(frozen=True)
class Unit:
    name: str
    kind: str
    path: Path
    query: exp.Query
    dependencies: frozenset[str]
    description: str
    layer: str | None = None
    grain: tuple[str, ...] = ()
    materialization: str = "view"
    relation: str | None = None
    unique_key: tuple[str, ...] = ()
    partition_by: str | None = None
    window: str | None = None
    windows: tuple[str, ...] = ()
    columns: Mapping[str, str] | None = None
    column_descriptions: Mapping[str, str] | None = None


class Project(ScriptableProject):
    def __init__(
        self,
        root: Path | None = None,
        dialect: str = "duckdb",
        units: dict[str, Unit] | None = None,
        *,
        layers=None,
        model_directory="models",
        windows=None,
        full_refresh=False,
    ):
        if not isinstance(dialect, str) or not dialect:
            raise SelectJoinError("Invalid dialect: use a non-empty SQLGlot dialect name.")
        try:
            Dialect.get_or_raise(dialect)
        except (TypeError, ValueError) as error:
            raise SelectJoinError(f"Invalid dialect {dialect!r}: {error}") from error
        self.root = Path(root or ".").resolve()
        self.dialect = dialect
        self.units = units if units is not None else {}
        self._base_units = dict(self.units)
        self._specs = {}
        self._namespace = None
        self._dirty = units is None
        self.layers: dict[str, Layer] = layers if layers is not None else load_layers({})
        self.model_directory = model_directory
        self._analysis = None
        self.windows = windows or {}
        self.full_refresh = full_refresh
        # Units imported from [packages.*]; they belong to another project.
        self.externals = {}

    @classmethod
    def load(cls, path: str | Path = ".", *, as_of=None, full_refresh=False) -> "Project":
        root = Path(path).resolve()
        config_path = root / "selectjoin.toml"
        try:
            config = tomllib.loads(config_path.read_text())
        except FileNotFoundError as error:
            raise SelectJoinError(
                f"No selectjoin.toml in {root}. Run 'selectjoin init PATH'."
            ) from error
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise SelectJoinError(f"Cannot read {config_path}: {error}") from error
        dialect = config.get("dialect", "duckdb")
        if not isinstance(dialect, str) or not dialect:
            raise SelectJoinError("'dialect' must be a non-empty SQLGlot dialect name.")
        try:
            Dialect.get_or_raise(dialect)
        except (ValueError, TypeError) as error:
            raise SelectJoinError(f"Invalid dialect {dialect!r}: {error}") from error
        layers = load_layers(config)
        from .windows import resolve_windows

        windows = resolve_windows(config, as_of=as_of)

        project = cls(
            root,
            dialect,
            layers=layers,
            model_directory=config.get("models", "models"),
            windows=windows,
            full_refresh=full_refresh,
        )
        project._namespace = "_selectjoin_project_" + sha256(str(root).encode()).hexdigest()[:16]
        from .packages import load_packages

        project.externals = load_packages(project, config, root)
        broken = []
        with project._imports():
            for kind, key in (("source", "sources"), ("model", "models")):
                directory = config.get(key, key)
                if not isinstance(directory, str):
                    raise SelectJoinError(f"'{key}' must be a project-relative directory name.")
                folder = (root / directory).resolve()
                if not folder.is_relative_to(root) or folder == root:
                    raise SelectJoinError(f"'{key}' must be a directory inside the project.")
                if not folder.is_dir():
                    raise SelectJoinError(f"Missing {key} directory: {folder}")
                for file in sorted(folder.rglob("*.py")):
                    relative = file.relative_to(folder).with_suffix("")
                    if any(part.startswith("_") for part in relative.parts):
                        continue
                    if not all(_IDENTIFIER.fullmatch(part) for part in relative.parts):
                        raise SelectJoinError(f"Invalid unit filename: {file}")
                    inferred_layer, name_parts = (
                        layer_for_file(relative.parts, layers)
                        if kind == "model"
                        else ("source", relative.parts)
                    )
                    name = ".".join(name_parts)
                    module_parts = file.relative_to(root).with_suffix("").parts
                    if not all(part.isidentifier() for part in module_parts):
                        raise SelectJoinError(f"Python directories must have valid names: {file}")
                    try:
                        module_name = project._namespace + "." + ".".join(module_parts)
                        module = importlib.import_module(module_name)
                        definition = getattr(module, "build", None)
                        if not isinstance(definition, Definition) or definition.kind != kind:
                            raise SelectJoinError(
                                f"Export a build(ctx) function decorated with @{kind}."
                            )
                        name = definition.name or name
                        if name in project._specs:
                            raise SelectJoinError(
                                f"Duplicate name '{name}': {project._specs[name].path} and {file}"
                            )
                        layer = definition.layer or inferred_layer
                        if (
                            inferred_layer
                            and definition.layer
                            and inferred_layer != definition.layer
                        ):
                            raise SelectJoinError(
                                f"Layer '{definition.layer}' conflicts with folder layer "
                                f"'{inferred_layer}'."
                            )
                        project._register(name, definition, path=file, layer=layer)
                    except Exception as error:
                        # Collect instead of stopping, so every unreadable file is reported.
                        if isinstance(error, SelectJoinError) and error.located:
                            broken.append(error)
                        elif isinstance(error, SyntaxError):
                            broken.append(
                                SelectJoinError.at(
                                    f"Python syntax error: {error.msg}.",
                                    file=file.relative_to(root),
                                    line=error.lineno,
                                )
                            )
                        else:
                            broken.append(
                                SelectJoinError.at(
                                    str(error),
                                    file=file.relative_to(root),
                                    suggestion=getattr(error, "suggestion", None),
                                )
                            )
            if broken:
                raise combine(broken)
            if not project._specs:
                raise SelectJoinError(
                    "No sources or models found. Add a Python file with build(ctx)."
                )
            project.validate()
        return project

    def inspect(self, name: str, *, include_expanded=True) -> dict:
        self._ensure_validated()
        from .inspection import describe

        info = describe(self, name, include_expanded=include_expanded)
        try:
            info["checks"] = [
                {"name": check.name, "description": check.description}
                for check in self.checks()
                if check.model == name
            ]
        except SelectJoinError as error:
            info["checks"] = []
            info["checks_error"] = str(error)
        return info

    def lineage(self, name: str | None = None, column: str | None = None, **options) -> dict:
        self._ensure_validated()
        from .inspection import graph

        return graph(self, name, column, **options)

    def materialize(self, name: str, *, dialect=None) -> str:
        self._ensure_validated()
        unit = self.unit(name)
        if unit.kind == "source":
            raise SelectJoinError("Sources describe existing tables and cannot be materialized.")
        if unit.materialization == "ephemeral":
            return self.compile(name, dialect=dialect)
        if unit.materialization == "incremental" and not self.full_refresh:
            from .incremental import merge_sql

            return merge_sql(self, unit, dialect=dialect or self.dialect)
        from sqlglot import parse_one

        query = parse_one(self.compile(name, readable=True), dialect=self.dialect)
        statement = exp.Create(
            this=exp.to_table(unit.relation or name, dialect=self.dialect),
            kind="TABLE" if unit.materialization == "incremental" else unit.materialization.upper(),
            expression=query,
        )
        try:
            return (
                statement.sql(
                    dialect=dialect or self.dialect, pretty=True, unsupported_level=ErrorLevel.RAISE
                )
                + ";\n"
            )
        except Exception as error:
            raise SelectJoinError(f"Cannot materialize '{name}': {error}") from error

    @staticmethod
    def _package(name: str, folder: Path):
        if name not in sys.modules:
            module = ModuleType(name)
            module.__path__ = [str(folder)]
            module.__package__ = name
            sys.modules[name] = module

    @staticmethod
    def _validate_query(name, kind, query):
        dependencies = set()
        physical_tables = []
        if any(isinstance(node, (exp.DDL, exp.DML, exp.Into)) for node in query.walk()):
            raise SelectJoinError("Models and sources must be SELECT/set queries without writes.")
        if any(not select.expressions for select in query.find_all(exp.Select)):
            raise SelectJoinError("SELECT queries must specify at least one projection.")
        for cte in query.find_all(exp.CTE):
            if cte.alias.lower().startswith("__sj_"):
                raise SelectJoinError("CTE names beginning '__sj_' are reserved for compilation.")
        for table in query.find_all(exp.Table):
            reference = table.meta.get("selectjoin_ref")
            if reference is not None:
                if kind == "source":
                    raise SelectJoinError(f"Source '{name}' can only reference physical tables.")
                if table.name != reference_name(reference) or table.db or table.catalog:
                    raise SelectJoinError(f"Reference '{reference}' was modified; use ctx.ref().")
                dependencies.add(reference)
        # Scope resolution distinguishes physical tables from local CTE names,
        # including nested CTEs and CTEs that shadow a physical table name.
        for scope in traverse_scope(query):
            # SQLGlot raises on duplicate relation aliases when resolving this.
            _ = scope.selected_sources
            for value in scope.sources.values():
                if not isinstance(value, exp.Table) or not isinstance(value.this, exp.Identifier):
                    continue
                if value.meta.get("selectjoin_ref") is None:
                    physical_tables.append(value)
                    if value.name.lower().startswith("__sj_"):
                        raise SelectJoinError("Table names beginning '__sj_' are reserved.")
                    if kind == "model":
                        raise SelectJoinError(
                            f"Model '{name}' references raw table '{value.sql()}'; "
                            "declare it in a source and use ctx.ref()."
                        )
        if kind == "source" and not physical_tables:
            raise SelectJoinError(f"Source '{name}' must reference at least one physical table.")
        return dependencies

    def unit(self, name: str) -> Unit:
        self._ensure_validated()
        try:
            return self.units[name]
        except KeyError as error:
            suggestion = closest(name, self.units) if isinstance(name, str) else None
            hint = f" Did you mean '{suggestion}'?" if suggestion else " Use 'selectjoin list'."
            failure = SelectJoinError(f"Unknown model or source '{name}'.{hint}")
            failure.suggestion = suggestion
            raise failure from error

    def _validate_graph(self):
        for unit in self.units.values():
            for dependency in sorted(unit.dependencies):
                if dependency not in self.units:
                    raise unknown_unit(unit.name, dependency, self.units)
            for table in unit.query.find_all(exp.Table):
                expected = table.meta.get("selectjoin_expected_kind")
                reference = table.meta.get("selectjoin_ref")
                if expected and self.unit(reference).kind != expected:
                    raise SelectJoinError(
                        f"'{unit.name}': source('{reference}') references a model; use ref()."
                    )
        self.order()

    def order(self, name: str | None = None) -> list[str]:
        """Topological order, optionally restricted to one unit and its ancestors."""
        self._ensure_validated()
        ordered, complete, active, path = [], set(), set(), []
        for root in [name] if name is not None else sorted(self.units):
            stack = [(root, False)]
            while stack:
                current, exiting = stack.pop()
                if exiting:
                    path.pop()
                    active.remove(current)
                    complete.add(current)
                    ordered.append(current)
                    continue
                if current in active:
                    cycle = path[path.index(current) :] + [current]
                    raise SelectJoinError("Dependency cycle: " + " -> ".join(cycle))
                if current in complete:
                    continue
                unit = self.unit(current)
                path.append(current)
                active.add(current)
                stack.append((current, True))
                stack.extend(
                    (dependency, False) for dependency in sorted(unit.dependencies, reverse=True)
                )
        return ordered

    def related(self, name: str, direction: str, *, direct: bool = False) -> list[str]:
        self.unit(name)
        if direction == "upstream":
            edges = {name: unit.dependencies for name, unit in self.units.items()}
        elif direction == "downstream":
            edges = {name: set() for name in self.units}
            for unit in self.units.values():
                for dependency in unit.dependencies:
                    edges[dependency].add(unit.name)
        else:
            raise SelectJoinError("Direction must be upstream or downstream.")
        found, pending = set(), list(edges[name])
        while pending:
            current = pending.pop()
            if current not in found:
                found.add(current)
                if not direct:
                    pending.extend(edges[current])
        return sorted(found)

    def in_layer(self, layer: str) -> list[str]:
        if layer != "source" and layer not in self.layers:
            raise SelectJoinError(f"Unknown layer '{layer}'. Use 'selectjoin layers'.")
        return [name for name in self.order() if self.units[name].layer == layer]

    def models(self, *, layer: str | None = None) -> list[Unit]:
        """Select model metadata for ordinary Python loops and reusable actions."""
        self._ensure_validated()
        names = self.in_layer(layer) if layer else self.order()
        return [self.units[name] for name in names if self.units[name].kind == "model"]

    def checks(self, *, layer: str | None = None) -> list[Check]:
        """Load scripts/checks.py: build(project) returning or yielding Check objects.

        A checks.py in the project root, where checks used to live, still works.
        """
        self._ensure_validated()
        selected = set(self.in_layer(layer)) if layer else None
        current, legacy = self.root / "scripts" / "checks.py", self.root / "checks.py"
        if current.exists() and legacy.exists():
            raise SelectJoinError(
                "Data checks are defined twice: in scripts/checks.py and in checks.py. "
                "Keep scripts/checks.py and delete the other."
            )
        if not current.exists() and not legacy.exists():
            return []
        label, module_name = (
            ("scripts/checks.py", "scripts.checks") if current.exists() else ("checks.py", "checks")
        )
        namespace = "_selectjoin_project_" + sha256(str(self.root).encode()).hexdigest()[:16]
        self._package(namespace, self.root)
        finder = _ProjectFinder(namespace, self.root)
        sys.meta_path.insert(0, finder)
        try:
            module = importlib.import_module(namespace + "." + module_name)
            build = getattr(module, "build", None)
            if not callable(build):
                raise SelectJoinError("Export a build(project) function returning/yielding checks.")
            checks = list(build(self))
            names = set()
            for check in checks:
                self._validate_check(check)
                if check.name in names:
                    raise SelectJoinError(f"Duplicate check name '{check.name}'.")
                names.add(check.name)
            return [check for check in checks if selected is None or check.model in selected]
        except Exception as error:
            raise SelectJoinError(f"{label}: {error}") from error
        finally:
            sys.meta_path.remove(finder)
            for module_name in list(sys.modules):
                if module_name == namespace or module_name.startswith(namespace + "."):
                    del sys.modules[module_name]

    def _validate_check(self, check):
        if not isinstance(check, Check):
            raise SelectJoinError("build(project) must return/yield Check objects.")
        if not isinstance(check.name, str) or not all(
            _IDENTIFIER.fullmatch(part) for part in check.name.split(".")
        ):
            raise SelectJoinError("Check names must be dot-separated Python identifiers.")
        self.unit(check.model)
        query = check.query.to_expression() if isinstance(check.query, Query) else check.query
        if not isinstance(query, exp.Query):
            raise SelectJoinError(f"Check '{check.name}' must be a SELECT/set query.")
        dependencies = self._validate_query(check.name, "model", query)
        for dependency in dependencies:
            self.unit(dependency)
        if check.model not in dependencies:
            raise SelectJoinError(f"Check '{check.name}' must reference its model '{check.model}'.")
        from .inspection import validate_check

        validate_check(self, query, dependencies)
        return query.copy(), dependencies

    def new_model(self, name: str, *, layer: str, upstream: str, grain=()) -> tuple[str, Path]:
        if layer not in self.layers:
            raise SelectJoinError(f"Unknown model layer '{layer}'. Use 'selectjoin layers'.")
        self.unit(upstream)
        if not _IDENTIFIER.fullmatch(name):
            raise SelectJoinError("New model names must be simple Python identifiers.")
        settings = self.layers[layer]
        name = name if name.startswith(settings.prefix) else settings.prefix + name
        if name in self.units:
            raise SelectJoinError(f"Model or source '{name}' already exists.")
        path = self.root / self.model_directory / settings.path / (name + ".py")
        if not path.resolve().is_relative_to(self.root):
            raise SelectJoinError("New model files must remain inside the project.")
        if path.exists():
            raise SelectJoinError(f"Refusing to replace existing file: {path}")
        grain = (grain,) if isinstance(grain, str) else tuple(grain)
        if not all(isinstance(column, str) and column.strip() for column in grain):
            raise SelectJoinError("grain must contain non-empty output column names.")
        factory = "source" if self.unit(upstream).kind == "source" else "ref"
        columns = self._analysis[upstream]["columns"]
        from .sql_api import Table

        def reference(column):
            # Attribute access reads best; fall back to item access for names that
            # are not identifiers or would shadow a method such as `count`.
            plain = column.isidentifier() and not keyword.iskeyword(column)
            if plain and not column.startswith("_") and not hasattr(Table, column):
                return f"inputs.{column}"
            return f"inputs.c[{json.dumps(column)}]"

        outputs = (
            "".join(f"        {reference(column)},\n" for column in columns)
            if columns
            else '        "*",\n'
        )
        keys = (
            json.dumps(grain[0])
            if len(grain) == 1
            else "(" + ", ".join(map(json.dumps, grain)) + ")"
        )
        decorator = f"@model(grain={keys})" if grain else "@model"
        content = (
            f"from selectjoin import model, {factory}, select\n\n\n"
            f"{decorator}\n"
            "def build():\n"
            f"    # {' '.join(settings.description.split())}\n"
            f"    inputs = {factory}({json.dumps(upstream)})\n"
            f"    return select(\n{outputs}    ).from_(inputs)\n"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return name, path

    def compile(
        self, name: str, *, dialect: str | None = None, pretty: bool = True, readable: bool = True
    ) -> str:
        self._ensure_validated()
        unit = self.unit(name)
        return self._compile_query(name, unit.query, unit.dependencies, dialect, pretty, readable)

    def compile_check(
        self, check: Check | str, *, dialect: str | None = None, pretty: bool = True
    ) -> str:
        self._ensure_validated()
        if isinstance(check, str):
            name = check
            check = next((item for item in self.checks() if item.name == name), None)
            if check is None:
                raise SelectJoinError(f"Unknown check '{name}'. Use 'selectjoin checks'.")
        query, dependencies = self._validate_check(check)
        return self._compile_query(check.name, query, dependencies, dialect, pretty)

    def compile_parameters(self, name, parameters, *, dialect=None, pretty=True):
        from .query_operations import bind_parameters

        return bind_parameters(
            self.compile(name, dialect=dialect, pretty=pretty), parameters, dialect or self.dialect
        )

    def _compile_query(self, name, query, dependencies, dialect, pretty, readable=True):
        query = query.copy()
        ancestors = list(
            dict.fromkeys(
                ancestor
                for dependency in sorted(dependencies)
                for ancestor in self.order(dependency)
            )
        )
        if ancestors:
            ctes = [
                exp.CTE(
                    this=self.units[ancestor].query.copy(),
                    alias=exp.TableAlias(this=exp.to_identifier(reference_name(ancestor))),
                )
                for ancestor in ancestors
            ]
            existing = query.args.get("with_")
            with_ = existing.copy() if existing else exp.With()
            with_.set("expressions", ctes + (existing.expressions if existing else []))
            query.set("with_", with_)
        from .function_registry import lower_functions

        query = lower_functions(query, dialect or self.dialect)
        from .capabilities import validate_features

        validate_features(query, dialect or self.dialect)
        if readable:
            from .rendering import readable_references

            query = readable_references(query, self.units)
        try:
            from .rendering import cte_query

            query = cte_query(query)
            output = query.sql(
                dialect=dialect or self.dialect, pretty=pretty, unsupported_level=ErrorLevel.RAISE
            )
        except Exception as error:
            raise SelectJoinError(f"Cannot compile '{name}': {error}") from error
        return output.rstrip(";") + ";\n"
