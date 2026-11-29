"""Reject known unsupported syntax rather than emitting misleading SQL."""

from sqlglot import exp

from .api import SelectJoinError


def validate_features(tree, dialect):
    for node in tree.walk():
        if (
            isinstance(tree, exp.Query)
            and isinstance(
                node,
                (
                    exp.RowNumber,
                    exp.Rank,
                    exp.DenseRank,
                    exp.PercentRank,
                    exp.CumeDist,
                    exp.Lag,
                    exp.Lead,
                    exp.FirstValue,
                    exp.LastValue,
                    exp.NthValue,
                    exp.Ntile,
                ),
            )
            and node.find_ancestor(exp.Window) is None
        ):
            raise SelectJoinError("Window functions require over() in a query.")
        if isinstance(node, exp.Window) and node.args.get("alias"):
            select = node.find_ancestor(exp.Select)
            declared = (
                {item.this.name for item in select.args.get("windows", [])} if select else set()
            )
            if node.args["alias"].name not in declared:
                raise SelectJoinError(f"Undeclared named window {node.args['alias'].name!r}.")
        if dialect is None:
            continue
        if isinstance(node, exp.Window) and dialect == "postgres":
            if node.this.find(exp.Distinct):
                raise SelectJoinError(
                    "DISTINCT window aggregates are not supported for 'postgres'."
                )
            if node.this.find(exp.WithinGroup) or node.this.find(exp.Median):
                raise SelectJoinError(
                    "Ordered-set window aggregates are not supported for 'postgres'."
                )
        if isinstance(node, exp.TryCast) and dialect == "postgres":
            raise SelectJoinError("TRY_CAST is not supported for 'postgres'; use cast().")
        if isinstance(node, exp.Struct) and dialect not in {
            "duckdb",
            "bigquery",
            "spark",
            "databricks",
        }:
            raise SelectJoinError(f"Named struct constructors are not supported for {dialect!r}.")
        if isinstance(node, exp.Pivot) and dialect in {"postgres", "sqlite"}:
            raise SelectJoinError(f"PIVOT/UNPIVOT is not supported for {dialect!r}.")
        if isinstance(node, exp.Pivot) and not node.unpivot and dialect == "duckdb":
            if any(value.find(exp.Filter) for value in node.expressions):
                raise SelectJoinError("DuckDB PIVOT ignores FILTER; filter inputs before pivoting.")
            if any(not isinstance(value.unalias(), exp.AggFunc) for value in node.expressions):
                raise SelectJoinError(
                    "DuckDB PIVOT requires direct aggregates; compute derived metrics afterwards."
                )
        if isinstance(node, exp.Lateral) and dialect == "sqlite":
            raise SelectJoinError("LATERAL joins are not supported for 'sqlite'.")
        if isinstance(node, (exp.Array, exp.Unnest)) and dialect == "sqlite":
            raise SelectJoinError("Array constructors/UNNEST are not supported for 'sqlite'.")
        if isinstance(node, (exp.Rollup, exp.Cube, exp.GroupingSets)) and dialect == "sqlite":
            raise SelectJoinError("Grouping sets are not supported for 'sqlite'.")
