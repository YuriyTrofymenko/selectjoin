"""Infer query outputs from declared/resolved contracts, never live databases."""

from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import MappingSchema

from .api import SelectJoinError


def declared_schema(tables, dialect=None):
    """Contract column names are literal identifiers, including mixed case and dots."""
    schema = MappingSchema(dialect=dialect)
    for table, columns in tables:
        schema.add_table(
            table,
            column_mapping={
                exp.to_identifier(name, quoted=True): dtype for name, dtype in columns.items()
            },
            match_depth=False,
        )
    return schema


def output_schema(query, dialect=None):
    from .function_registry import lower_functions

    tree = lower_functions(query, dialect)
    tables = []
    complete = True
    for scope in traverse_scope(tree):
        for table in scope.sources.values():
            if not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier):
                continue
            schema = table.meta.get("selectjoin_schema")
            resolver = table.meta.get("selectjoin_schema_resolver")
            if schema is None and resolver is not None:
                schema = resolver()
            if schema is None:
                complete = False
            else:
                key = table.copy()
                key.set("alias", None)
                tables.append((key, schema))
    schemas = declared_schema(tables, dialect)
    try:
        tree = qualify(
            tree, dialect=dialect, schema=schemas, identify=False, validate_qualify_columns=complete
        )
        tree = annotate_types(tree, dialect=dialect, schema=schemas)
    except Exception as error:
        raise SelectJoinError(f"Cannot resolve query columns: {error}") from error
    names = tree.named_selects
    if not names or "*" in names or not all(names):
        return None
    if len(set(names)) != len(names):
        raise SelectJoinError("Output columns must have unique names; select explicit aliases.")
    return {
        item.alias_or_name: item.type.sql(dialect=dialect) if item.type else "UNKNOWN"
        for item in tree.selects
    }
