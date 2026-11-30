"""Small authoring API; queries are ordinary SQLGlot expression trees."""

import re
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Callable

from sqlglot import exp, parse


class SelectJoinError(ValueError):
    """An actionable project or compilation error.

    Errors that belong to a place in the project carry it as data (file, line,
    suggestion), so tools do not have to parse the message.
    """

    file: str | None = None
    line: int | None = None
    suggestion: str | None = None

    @classmethod
    def at(cls, message, *, file, line=None, unit=None, suggestion=None):
        """Build an error that names where it happened: file[:line] (unit): message."""
        location = f"{file}:{line}" if line else str(file)
        text = f"{location}{f' ({unit})' if unit else ''}: {message}"
        if suggestion and "Did you mean" not in text:
            text += f" Did you mean '{suggestion}'?"
        error = cls(text)
        error.file, error.line, error.suggestion = str(file), line, suggestion
        return error

    @property
    def located(self) -> bool:
        return self.file is not None


class SelectJoinErrors(SelectJoinError):
    """Several independent problems found in one pass over a project."""

    def __init__(self, errors):
        self.errors = list(errors)
        lines = [f"{len(self.errors)} problems found."]
        lines += [f"  {index}. {error}" for index, error in enumerate(self.errors, 1)]
        super().__init__("\n".join(lines))
        first = self.errors[0]
        self.file, self.line, self.suggestion = first.file, first.line, first.suggestion


def combine(errors):
    """One error as it is; several as a single numbered report."""
    return errors[0] if len(errors) == 1 else SelectJoinErrors(errors)


def closest(name, candidates):
    """The most similar known name, for a 'Did you mean' hint."""
    from difflib import get_close_matches

    matches = get_close_matches(name, sorted(candidates), n=1)
    return matches[0] if matches else None


def unknown_unit(owner, name, known):
    """A reference to a unit that does not exist, with the nearest real name."""
    suggestion = closest(name, known)
    hint = f" Did you mean '{suggestion}'?" if suggestion else ""
    error = SelectJoinError(f"'{owner}' references unknown unit '{name}'.{hint}")
    error.suggestion = suggestion
    return error


@dataclass(frozen=True)
class Incremental:
    """Generate merge SQL; partition_by/window bound matching, not physical DDL."""

    key: str | tuple[str, ...]
    strategy: str = "merge"
    partition_by: str | None = None
    window: str | None = None

    def __post_init__(self):
        if self.strategy != "merge":
            raise SelectJoinError("Incremental currently supports strategy='merge' only.")
        try:
            keys = (self.key,) if isinstance(self.key, str) else tuple(self.key)
        except TypeError as error:
            raise SelectJoinError("Incremental key must contain output column names.") from error
        object.__setattr__(self, "key", keys)
        _decorate(
            "model",
            materialization="incremental",
            unique_key=keys,
            partition_by=self.partition_by,
            window=self.window,
        )


_ACTIVE_CONTEXT = ContextVar("selectjoin_build_context", default=None)


@contextmanager
def building(context):
    """Scope convenience references to one builder, including on failure."""
    token = _ACTIVE_CONTEXT.set(context)
    try:
        yield
    finally:
        _ACTIVE_CONTEXT.reset(token)


def current_context():
    context = _ACTIVE_CONTEXT.get()
    if context is None:
        raise SelectJoinError("source(), ref(), table(), and window() belong inside build().")
    return context


def ref(name, *, alias=None):
    """Reference an upstream source or model with qualified Python columns."""
    from .sql_api import Table

    context = current_context()
    return Table(context.ref(name, alias=alias), context.dialect)


def table(name, *, schema=None, alias=None):
    """Declare a physical input inside a source builder; never access a database."""
    from .sql_api import Table

    context = current_context()
    return Table(context.table(name, schema=schema, alias=alias), context.dialect)


def snapshot_table(name, *, snapshot="metadata.json"):
    """Select a physical input's columns from an offline snapshot beside the project."""
    from pathlib import Path

    from .metadata import MetadataSnapshot, _snapshot_schema

    context = current_context()
    if context.kind != "source":
        raise SelectJoinError("snapshot_table() belongs in a source builder; models use source().")
    if not isinstance(snapshot, MetadataSnapshot):
        path = Path(snapshot)
        if not path.is_absolute() and context._project_path is not None:
            path = context._project_path / path
        snapshot = MetadataSnapshot.load(path)
    if snapshot.dialect != context.dialect:
        raise SelectJoinError(
            f"Snapshot dialect '{snapshot.dialect}' does not match "
            f"project dialect '{context.dialect}'."
        )
    metadata = snapshot.table(name)
    columns = _snapshot_schema(metadata, context.dialect)
    if not columns:
        raise SelectJoinError(f"Snapshot table {name!r} has no columns; refresh its metadata.")
    return table(metadata.relation_sql(context.dialect), schema=columns).select(*columns)


def window(name="daily"):
    return current_context().window(name)


@dataclass(frozen=True)
class Definition:
    kind: str
    builder: Callable
    description: str = ""
    layer: str | None = None
    grain: tuple[str, ...] = ()
    materialization: str = "view"
    relation: str | None = None
    unique_key: tuple[str, ...] = ()
    partition_by: str | None = None
    window: str | None = None
    name: str | None = None
    column_descriptions: Mapping[str, str] = field(default_factory=dict, compare=False)


def _decorate(
    kind,
    fn=None,
    *,
    description="",
    layer=None,
    grain=(),
    materialization="view",
    relation=None,
    unique_key=(),
    partition_by=None,
    window=None,
    name=None,
    column_descriptions=None,
):
    if column_descriptions is None:
        column_descriptions = {}
    if not isinstance(column_descriptions, Mapping) or not all(
        isinstance(key, str) and key and isinstance(value, str) and value.strip()
        for key, value in column_descriptions.items()
    ):
        raise SelectJoinError("column_descriptions must map output column names to text.")
    if name is not None and (
        not isinstance(name, str)
        or not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", part) for part in name.split("."))
    ):
        raise SelectJoinError("Declared names must be dot-separated Python identifiers.")
    if isinstance(materialization, Incremental):
        if unique_key or partition_by is not None or window is not None:
            raise SelectJoinError(
                "Put key, partition_by, and window inside Incremental(); "
                "do not mix it with legacy incremental arguments."
            )
        unique_key = materialization.key
        partition_by, window = materialization.partition_by, materialization.window
        materialization = "incremental"
    if isinstance(grain, str):
        grain = (grain,)
    else:
        grain = tuple(grain)
    if not all(isinstance(column, str) and column.strip() for column in grain):
        raise SelectJoinError("grain must contain non-empty output column names.")
    if materialization not in ("view", "table", "ephemeral", "incremental"):
        raise SelectJoinError("materialization must be view, table, ephemeral, or incremental.")
    unique_key = (unique_key,) if isinstance(unique_key, str) else tuple(unique_key)
    if not all(isinstance(key, str) and key.strip() for key in unique_key):
        raise SelectJoinError("unique_key must contain non-empty output column names.")
    if len(unique_key) != len(set(unique_key)):
        raise SelectJoinError("unique_key must not contain duplicate columns.")
    if any(
        value is not None and (not isinstance(value, str) or not value.strip())
        for value in (partition_by, window)
    ):
        raise SelectJoinError("partition_by and window must be non-empty strings.")
    if materialization == "incremental" and not unique_key:
        raise SelectJoinError(
            "Incremental models require an explicit unique_key for merging overlaps."
        )
    if bool(partition_by) != bool(window):
        raise SelectJoinError(
            "Specify both partition_by and window for target partition filtering."
        )
    if partition_by and (materialization != "incremental" or partition_by not in unique_key):
        raise SelectJoinError("Incremental partition_by must be part of the immutable unique_key.")
    if relation is not None:
        table = exp.to_table(relation)
        if not isinstance(table.this, exp.Identifier):
            raise SelectJoinError("relation must be a table name.")

    def wrap(builder):
        return Definition(
            kind,
            builder,
            description or (builder.__doc__ or "").strip(),
            layer,
            grain,
            materialization if kind == "model" else "external",
            relation,
            unique_key,
            partition_by,
            window,
            name,
            {key: value.strip() for key, value in column_descriptions.items()},
        )

    return wrap(fn) if fn is not None else wrap


def model(
    fn=None,
    *,
    description="",
    layer=None,
    grain=(),
    materialization="view",
    relation=None,
    unique_key=(),
    partition_by=None,
    window=None,
    name=None,
    column_descriptions=None,
):
    """Mark build() or build(run) exported by a model file; build(ctx) still works."""
    return _decorate(
        "model",
        fn,
        description=description,
        layer=layer,
        grain=grain,
        materialization=materialization,
        relation=relation,
        unique_key=unique_key,
        partition_by=partition_by,
        window=window,
        name=name,
        column_descriptions=column_descriptions,
    )


def source(fn=None, *, description="", grain=(), name=None, column_descriptions=None):
    """Decorate a source builder, or reference a declared source via source('name')."""
    if isinstance(fn, str):
        if description or grain or name is not None or column_descriptions:
            raise SelectJoinError("source('name') is a reference, without decorator options.")
        result = ref(fn)
        result._relation.meta["selectjoin_expected_kind"] = "source"
        return result
    return _decorate(
        "source",
        fn,
        description=description,
        grain=grain,
        name=name,
        column_descriptions=column_descriptions,
    )


def reference_name(name: str) -> str:
    # The hash distinguishes nested names such as a.b from a_b.
    suffix = sha256(name.encode()).hexdigest()[:10]
    prefix = re.sub(r"[^a-z0-9_]", "_", name.lower())[:40]
    return f"__sj_{prefix}_{suffix}"


def readable_name(name: str) -> str:
    """Keep readable identifiers within PostgreSQL's 63-byte limit."""
    return name if len(name) <= 63 else name[:48] + "_" + sha256(name.encode()).hexdigest()[:10]


@dataclass(frozen=True)
class Context:
    name: str
    kind: str
    dialect: str
    _root: object = field(default=None, repr=False, compare=False)
    _windows: dict = field(default_factory=dict, repr=False, compare=False)
    full_refresh: bool = False
    _used_windows: set = field(default_factory=set, repr=False, compare=False)
    _schema_resolver: object = field(default=None, repr=False, compare=False)
    _project_path: object = field(default=None, repr=False, compare=False)

    @property
    def is_incremental(self):
        """Compilation mode; no destination table existence is inferred."""
        return not self.full_refresh

    def window(self, name="daily"):
        if name not in self._windows:
            raise SelectJoinError(
                f"Unknown window '{name}'; configure [windows.{name}] in selectjoin.toml."
            )
        self._used_windows.add(name)
        return self._windows[name]

    def query(self, name: str):
        """Start a pipeline over an upstream model. Steps follow Python call order."""
        from .relation import Relation

        return Relation.from_expression(exp.select("*").from_(self.ref(name)), dialect=self.dialect)

    def component(self, module: str, name: str):
        """Import a project component without counting relative-import dots."""
        import importlib

        if self._root is None:
            raise SelectJoinError("ctx.component() is available inside project builders.")
        if not all(part.isidentifier() for part in module.split(".")) or not name.isidentifier():
            raise SelectJoinError("Component module and name must be Python identifiers.")
        return getattr(importlib.import_module(f"{self._root}.{module}"), name)

    def ref(self, name: str, *, alias: str | None = None) -> exp.Table:
        """Reference a model or source; its query becomes an upstream CTE."""
        if self.kind == "source":
            raise SelectJoinError(
                f"Source '{self.name}' cannot reference '{name}'; use ctx.table()."
            )
        if not isinstance(name, str) or not name:
            raise SelectJoinError("ctx.ref() requires a non-empty model or source name.")
        table = exp.to_table(reference_name(name))
        table.meta["selectjoin_ref"] = name
        table.meta["selectjoin_dialect"] = self.dialect
        if self._schema_resolver is not None:
            table.meta["selectjoin_schema_resolver"] = lambda: self._schema_resolver(name)
        return table.as_(alias) if alias else table

    def table(self, name: str, *, alias: str | None = None, schema=None) -> exp.Table:
        """Declare a physical table, without contacting a database."""
        if self.kind != "source":
            raise SelectJoinError(f"Model '{self.name}' cannot use raw tables; use ctx.ref().")
        if not isinstance(name, str) or not name.strip():
            raise SelectJoinError("ctx.table() requires a non-empty physical table name.")
        table = exp.to_table(name, dialect=self.dialect)
        if not isinstance(table.this, exp.Identifier):
            raise SelectJoinError("ctx.table() requires a physical table name.")
        table.meta["selectjoin_dialect"] = self.dialect
        if schema is not None:
            if (
                not isinstance(schema, dict)
                or not schema
                or not all(
                    isinstance(key, str) and key and isinstance(value, str)
                    for key, value in schema.items()
                )
            ):
                raise SelectJoinError("schema must map column names to SQL type names.")
            table.meta["selectjoin_schema"] = {
                key: exp.DataType.build(value, dialect=self.dialect).sql(dialect=self.dialect)
                for key, value in schema.items()
            }
        return table.as_(alias) if alias else table

    def sql(self, text: str) -> exp.Expression:
        """Parse a SQL expression using this project's input dialect."""
        return sql(text, dialect=self.dialect)


def sql(text: str, *, dialect=None) -> exp.Expression:
    """Parse exactly one SQL expression or query for advanced construction."""
    expressions = [expression for expression in parse(text, read=dialect) if expression is not None]
    if len(expressions) != 1:
        raise SelectJoinError("sql() requires exactly one SQL expression or query.")
    return expressions[0]


def literal(value) -> exp.Expression:
    """Convert a Python value to a correctly escaped SQL literal."""
    return exp.convert(value)


def column(
    name, table=None, db=None, catalog=None, *, fields=None, quoted=None, copy=True, dialect=None
):
    """Build a column; dotted names such as 'orders.amount' are qualifiers."""
    if any(value is not None for value in (table, db, catalog, fields)):
        return exp.column(
            name, table=table, db=db, catalog=catalog, fields=fields, quoted=quoted, copy=copy
        )
    return exp.to_column(name, quoted=quoted, dialect=dialect, copy=copy)


def sum_if(value, condition, *, dialect=None):
    """Reusable conditional SUM component, usable inside any SELECT."""
    from .functions import sum_if as conditional_sum

    return conditional_sum(value, condition, dialect=dialect)
