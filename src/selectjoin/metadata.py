"""Read-only metadata SQL and portable snapshots. No database execution."""

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from sqlglot import exp, parse_one

from .api import SelectJoinError
from .query import Query


def _dialect(value):
    if value not in ("duckdb", "postgres"):
        raise SelectJoinError("Metadata currently supports dialect='duckdb' or 'postgres'.")
    return value


class MetadataQuery(Query):
    """Database-specific introspection SQL; transpiling it changes its meaning."""

    def sql(self, *, dialect=None, pretty=True):
        if dialect is not None and dialect != self.dialect:
            raise SelectJoinError("Build a new metadata query for the destination dialect.")
        return super().sql(dialect=self.dialect, pretty=pretty)


def _query(text, dialect, filters=(), ordering=()):
    tree = parse_one(text, read=_dialect(dialect))
    for column, value in filters:
        if value is not None:
            _text(value, column)
            tree = tree.where(exp.to_column(column).eq(exp.convert(value)))
    if ordering:
        tree = tree.order_by(*ordering)
    return MetadataQuery(tree, dialect)


def catalogs(*, dialect="duckdb"):
    """PostgreSQL cluster databases, or DuckDB databases attached to this session."""
    text = (
        "SELECT database_name AS catalog_name FROM duckdb_databases() WHERE NOT internal"
        if dialect == "duckdb"
        else "SELECT datname AS catalog_name FROM pg_catalog.pg_database WHERE datallowconn"
    )
    return _query(text, dialect, ordering=("catalog_name",))


def schemas(*, catalog=None, dialect="duckdb"):
    """Visible schemas. PostgreSQL is limited to the connected database."""
    return _query(
        "SELECT catalog_name, schema_name FROM information_schema.schemata",
        dialect,
        (("catalog_name", catalog),),
        ("catalog_name", "schema_name"),
    )


def tables(*, catalog=None, schema=None, dialect="duckdb"):
    """Visible tables and views, including their kind."""
    return _query(
        "SELECT table_catalog AS catalog_name, table_schema AS schema_name, "
        "table_name, table_type FROM information_schema.tables",
        dialect,
        (("table_catalog", catalog), ("table_schema", schema)),
        ("table_catalog", "table_schema", "table_name"),
    )


def columns(*, catalog=None, schema=None, table=None, dialect="duckdb"):
    """Visible columns, preserving full types, order, and known nullability."""
    if dialect == "duckdb":
        text = (
            "SELECT database_name AS catalog_name, schema_name, table_name, column_name, "
            "data_type, is_nullable, column_index AS ordinal_position "
            "FROM duckdb_columns() WHERE NOT internal"
        )
        filters = (("database_name", catalog), ("schema_name", schema), ("table_name", table))
        ordering = ("database_name", "schema_name", "table_name", "column_index")
    else:
        # information_schema supplies privilege-aware visibility/nullability;
        # format_type preserves lengths, decimal precision, arrays and domains.
        text = (
            "SELECT i.table_catalog AS catalog_name, i.table_schema AS schema_name, "
            "i.table_name, i.column_name, pg_catalog.format_type(a.atttypid, a.atttypmod) "
            "AS data_type, i.is_nullable = 'YES' AS is_nullable, i.ordinal_position "
            "FROM information_schema.columns AS i "
            "JOIN pg_catalog.pg_namespace AS n ON n.nspname = i.table_schema "
            "JOIN pg_catalog.pg_class AS c ON c.relnamespace = n.oid AND c.relname = i.table_name "
            "JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.oid AND a.attname = i.column_name "
            "WHERE a.attnum > 0 AND NOT a.attisdropped"
        )
        filters = (
            ("i.table_catalog", catalog),
            ("i.table_schema", schema),
            ("i.table_name", table),
        )
        ordering = ("i.table_catalog", "i.table_schema", "i.table_name", "i.ordinal_position")
    return _query(text, dialect, filters, ordering)


def _text(value, label, *, optional=False):
    if optional and value is None:
        return
    if not isinstance(value, str) or not value:
        raise SelectJoinError(f"Metadata {label} must be a non-empty string.")


@dataclass(frozen=True)
class ColumnMetadata:
    name: str
    data_type: str
    nullable: bool | None = None
    position: int | None = None

    def __post_init__(self):
        _text(self.name, "column name")
        _text(self.data_type, "data type")
        if self.nullable is not None and type(self.nullable) is not bool:
            raise SelectJoinError("Metadata nullable must be true, false, or null.")
        if self.position is not None and (type(self.position) is not int or self.position < 1):
            raise SelectJoinError("Metadata positions must be positive integers.")


@dataclass(frozen=True)
class SchemaMetadata:
    catalog: str | None
    name: str

    def __post_init__(self):
        _text(self.catalog, "catalog", optional=True)
        _text(self.name, "schema")


@dataclass(frozen=True)
class TableMetadata:
    name: str
    schema: str | None = None
    catalog: str | None = None
    columns: tuple[ColumnMetadata, ...] = ()
    kind: str = "BASE TABLE"

    def __post_init__(self):
        for label in ("name", "schema", "catalog"):
            _text(getattr(self, label), label, optional=label != "name")
        _text(self.kind, "table kind")
        object.__setattr__(self, "columns", tuple(self.columns))
        if any(not isinstance(item, ColumnMetadata) for item in self.columns):
            raise SelectJoinError("Table columns must be ColumnMetadata objects.")
        if len({item.name for item in self.columns}) != len(self.columns):
            raise SelectJoinError(f"Duplicate metadata columns for {self.name!r}.")
        positions = [item.position for item in self.columns if item.position is not None]
        if len(set(positions)) != len(positions):
            raise SelectJoinError(f"Duplicate metadata positions for {self.name!r}.")

    @property
    def column_types(self):
        return {item.name: item.data_type for item in self.columns}

    @property
    def logical_name(self):
        """Stable, collision-resistant project name, including catalog and schema."""
        parts = []
        for value in (self.catalog, self.schema, self.name):
            if value is None:
                continue
            name = re.sub(r"[^A-Za-z0-9_]", "_", value).strip("_") or "table"
            if not name[0].isalpha():
                name = "t_" + name
            if name != value:
                name += "_" + sha256(value.encode()).hexdigest()[:8]
            parts.append(name)
        return ".".join(parts)

    def relation_sql(self, dialect):
        """PostgreSQL catalog is provenance, not a cross-database table qualifier."""
        _dialect(dialect)
        return exp.Table(
            this=exp.to_identifier(self.name, quoted=True),
            db=exp.to_identifier(self.schema, quoted=True) if self.schema else None,
            catalog=(
                exp.to_identifier(self.catalog, quoted=True)
                if self.catalog and dialect == "duckdb"
                else None
            ),
        ).sql(dialect=dialect)


def _snapshot_schema(table, dialect):
    """Preserve vendor types in snapshots and expose unsupported types as UNKNOWN."""
    result = {}
    for name, dtype in table.column_types.items():
        try:
            result[name] = exp.DataType.build(dtype, dialect=dialect).sql(dialect=dialect)
        except Exception:
            result[name] = "UNKNOWN"
    return result


@dataclass(frozen=True)
class MetadataSnapshot:
    dialect: str
    tables: tuple[TableMetadata, ...] = ()
    catalogs: tuple[str, ...] = ()
    schemas: tuple[SchemaMetadata, ...] = ()

    def __post_init__(self):
        _dialect(self.dialect)
        for attribute, kind in (("tables", TableMetadata), ("schemas", SchemaMetadata)):
            values = tuple(getattr(self, attribute))
            if any(not isinstance(value, kind) for value in values):
                raise SelectJoinError(f"Snapshot {attribute} require {kind.__name__} objects.")
            object.__setattr__(self, attribute, values)
        object.__setattr__(self, "catalogs", tuple(self.catalogs))
        for catalog in self.catalogs:
            _text(catalog, "catalog")
        keys = [(item.catalog, item.schema, item.name) for item in self.tables]
        if len(set(keys)) != len(keys):
            raise SelectJoinError("Snapshot contains duplicate table identities.")

    def table(self, name):
        """Find an exact physical identifier; require qualification when ambiguous."""
        _text(name, "table identifier")
        try:
            identifier = exp.to_table(name, dialect=self.dialect)
        except Exception as error:
            raise SelectJoinError(f"Invalid snapshot table identifier {name!r}: {error}") from error
        if not isinstance(identifier.this, exp.Identifier) or any(
            value for key, value in identifier.args.items() if key not in {"this", "db", "catalog"}
        ):
            raise SelectJoinError("Snapshot lookup requires a physical table identifier.")
        matches = [
            table
            for table in self.tables
            if table.name == identifier.name
            and (not identifier.db or table.schema == identifier.db)
            and (not identifier.catalog or table.catalog == identifier.catalog)
        ]
        if not matches:
            raise SelectJoinError(f"Table {name!r} is not present in the metadata snapshot.")
        if len(matches) != 1:
            raise SelectJoinError(f"Snapshot table {name!r} is ambiguous; include schema/catalog.")
        return matches[0]

    @classmethod
    def from_rows(cls, *, dialect, columns=(), tables=(), catalogs=(), schemas=()):
        """Import mapping rows returned by these query builders, without executing SQL."""
        groups = {}
        kinds = {}
        for row in tables:
            key = _identity(row)
            kind = row.get("table_type", "UNKNOWN")
            if key in kinds and kinds[key] != kind:
                raise SelectJoinError("Conflicting metadata table kinds.")
            kinds[key] = kind
            groups.setdefault(key, [])
        for row in columns:
            key = _identity(row)
            nullable = row.get("is_nullable")
            if isinstance(nullable, str):
                nullable = {"YES": True, "NO": False}.get(nullable.upper(), nullable)
            try:
                item = ColumnMetadata(
                    row["column_name"], row["data_type"], nullable, row.get("ordinal_position")
                )
            except KeyError as error:
                raise SelectJoinError(f"Missing metadata column field: {error}.") from error
            groups.setdefault(key, []).append(item)
        result = []
        for key in sorted(groups, key=lambda key: tuple(value or "" for value in key)):
            fields = groups[key]
            fields.sort(key=lambda item: (item.position is None, item.position or 0))
            result.append(
                TableMetadata(key[2], key[1], key[0], tuple(fields), kinds.get(key, "UNKNOWN"))
            )
        catalog_names = set()
        for row in catalogs:
            if not isinstance(row, Mapping) or "catalog_name" not in row:
                raise SelectJoinError("Catalog rows need catalog_name.")
            _text(row["catalog_name"], "catalog")
            catalog_names.add(row["catalog_name"])
        schema_names = set()
        for row in schemas:
            if not isinstance(row, Mapping) or "schema_name" not in row:
                raise SelectJoinError("Schema rows need schema_name.")
            item = SchemaMetadata(row.get("catalog_name"), row["schema_name"])
            schema_names.add(item)
        catalog_names.update(item.catalog for item in result if item.catalog is not None)
        schema_names.update(
            SchemaMetadata(item.catalog, item.schema) for item in result if item.schema is not None
        )
        return cls(
            dialect,
            tuple(result),
            tuple(sorted(catalog_names)),
            tuple(sorted(schema_names, key=lambda item: (item.catalog or "", item.name))),
        )

    def to_dict(self):
        return {
            "version": 1,
            "dialect": self.dialect,
            "tables": [
                {**asdict(table), "columns": [asdict(item) for item in table.columns]}
                for table in self.tables
            ],
            "catalogs": list(self.catalogs),
            "schemas": [asdict(item) for item in self.schemas],
        }

    @classmethod
    def from_dict(cls, value):
        try:
            if (
                not isinstance(value, dict)
                or set(value) != {"version", "dialect", "tables", "catalogs", "schemas"}
                or type(value["version"]) is not int
                or value["version"] != 1
            ):
                raise SelectJoinError("Expected a version 1 metadata snapshot.")
            if any(not isinstance(value[key], list) for key in ("tables", "catalogs", "schemas")):
                raise SelectJoinError("Snapshot tables, catalogs and schemas must be arrays.")
            tables = [
                TableMetadata(
                    **{
                        **item,
                        "columns": tuple(ColumnMetadata(**column) for column in item["columns"]),
                    }
                )
                for item in value["tables"]
            ]
            return cls(
                value["dialect"],
                tuple(tables),
                tuple(value["catalogs"]),
                tuple(SchemaMetadata(**item) for item in value["schemas"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise SelectJoinError(f"Invalid metadata snapshot: {error}") from error

    def save(self, path, *, overwrite=False):
        """Save JSON; refuse existing files unless replacement is explicitly requested."""
        if type(overwrite) is not bool:
            raise SelectJoinError("overwrite must be a boolean.")
        path = Path(path)
        content = json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w" if overwrite else "x", encoding="utf-8") as output:
                output.write(content)
        except OSError as error:
            raise SelectJoinError(f"Cannot save metadata snapshot {path}: {error}") from error
        return path

    @classmethod
    def load(cls, path):
        try:
            return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            raise SelectJoinError(f"Cannot load metadata snapshot {path}: {error}") from error


def _identity(row):
    if not isinstance(row, Mapping) or "table_name" not in row:
        raise SelectJoinError("Metadata table/column rows need table_name.")
    key = (row.get("catalog_name"), row.get("schema_name"), row["table_name"])
    for label, value in zip(("catalog", "schema", "table"), key):
        _text(value, label, optional=label != "table")
    return key
