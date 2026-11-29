"""Reusable query transformations that users can import into any model."""

from sqlglot import exp, select

from .api import SelectJoinError, column, sql
from .query import Query


def latest_per_key(query: Query, *, by, order_by) -> Query:
    """Keep one row per key using a caller-specified ordering and tie breakers."""
    from .sql_api import Table

    qualifier = None
    if isinstance(query, Table):
        relation = query.to_expression()
        qualifier = relation.alias_or_name
        outputs = (
            relation.this.named_selects
            if isinstance(relation, exp.Subquery)
            else list(relation.meta.get("selectjoin_schema", {}))
        )
        if not outputs or "*" in outputs:
            raise SelectJoinError("Select explicit named columns before latest_per_key().")
        query = Query.from_(relation, dialect=query._dialect).select(
            *[query.c[name] for name in outputs]
        )
    keys = (by,) if isinstance(by, str) else tuple(by)
    ordering = (order_by,) if isinstance(order_by, str) else tuple(order_by)
    if not keys or not ordering:
        raise SelectJoinError("latest_per_key() needs key columns and an explicit row ordering.")
    original = query.to_expression()
    outputs = [expression.alias_or_name for expression in original.selects]
    if not outputs or any(not name or name == "*" for name in outputs):
        raise SelectJoinError(
            "Select explicit named columns before latest_per_key(); SELECT * is unknown."
        )
    if len(outputs) != len(set(outputs)) or "__sj_row_number" in outputs:
        raise SelectJoinError(
            "latest_per_key() requires unique output names without '__sj_row_number'."
        )

    def value(item):
        if isinstance(item, str):
            node = sql(item, dialect=query.dialect)
        elif hasattr(item, "to_expression"):
            node = item.to_expression()
        else:
            node = item.copy()
        for col in node.find_all(exp.Column):
            if qualifier and col.table == qualifier:
                col.set("table", None)
            elif col.table:
                raise SelectJoinError(
                    "latest_per_key() uses output columns; use unqualified column names "
                    "or columns belonging to the supplied CTE."
                )
        return node

    partitions = [value(key) for key in keys]
    ordered = []
    for item in ordering:
        if isinstance(item, str):
            # ORDER BY text has its own grammar: parsing it as an expression can
            # interpret DESC as an output alias instead of a sort direction.
            nodes = select("*").order_by(item, dialect=query.dialect).args["order"].expressions
            ordered.extend(value(node) for node in nodes)
        else:
            ordered.append(value(item))
    order = select("*").order_by(*ordered).args["order"]
    if any(col.table for value in (*partitions, order) for col in value.find_all(exp.Column)):
        raise SelectJoinError("latest_per_key() uses output columns; use unqualified column names.")
    window = exp.Window(this=exp.RowNumber(), partition_by=partitions, order=order)
    ranked = Query.from_(query.as_("__sj_candidates"), dialect=query.dialect).select(
        "*", **{"__sj_row_number": window}
    )
    return (
        Query.from_(ranked.as_("__sj_ranked"), dialect=query.dialect)
        .where(column("__sj_row_number").eq(exp.convert(1)))
        .select(*[exp.column(name, quoted=True) for name in outputs])
    )
