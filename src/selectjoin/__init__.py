"""Python query construction, local model compilation, and nothing to execute SQL."""

from sqlglot import exp
from sqlglot import select as native_select

from . import functions, metadata, presets
from .api import (
    Context,
    Incremental,
    column,
    literal,
    model,
    ref,
    snapshot_table,
    source,
    sql,
    sum_if,
    table,
    window,
)
from .building import build_project
from .checks import Check, freshness
from .expressions import Case, Frame, case, groups_between, if_else, range_between, rows_between
from .function_registry import FunctionRegistry, FunctionSpec
from .functions import dense_rank, lead, rank
from .metadata import ColumnMetadata, MetadataSnapshot, SchemaMetadata, TableMetadata
from .presets import relation
from .project import Project, SelectJoinError
from .query import Query
from .query_operations import CompiledSQL, recursive_cte, unnest
from .relation import Columns, Expr, Relation
from .sql_api import SQLQuery, Table, count, lag, row_number, select

__all__ = [
    "Case",
    "Frame",
    "FunctionRegistry",
    "FunctionSpec",
    "CompiledSQL",
    "case",
    "if_else",
    "rows_between",
    "range_between",
    "groups_between",
    "lead",
    "rank",
    "dense_rank",
    "recursive_cte",
    "unnest",
    "Check",
    "Columns",
    "ColumnMetadata",
    "Context",
    "Incremental",
    "MetadataSnapshot",
    "Project",
    "Query",
    "Relation",
    "SQLQuery",
    "SchemaMetadata",
    "Table",
    "TableMetadata",
    "Expr",
    "SelectJoinError",
    "column",
    "build_project",
    "count",
    "exp",
    "functions",
    "freshness",
    "literal",
    "lag",
    "model",
    "metadata",
    "native_select",
    "presets",
    "ref",
    "relation",
    "row_number",
    "select",
    "source",
    "snapshot_table",
    "sql",
    "sum_if",
    "table",
    "window",
]
