"""Generate merge SQL for review; never connect to or mutate a database."""

from sqlglot import exp, parse_one
from sqlglot.errors import ErrorLevel

from .api import SelectJoinError


def merge_sql(project, unit, *, dialect):
    if dialect not in {"duckdb", "postgres"}:
        raise SelectJoinError("Incremental MERGE currently supports duckdb and postgres output.")
    columns = list(project._analysis[unit.name]["columns"])
    query = parse_one(project.compile(unit.name, readable=True), read=project.dialect)
    taken = {table.name for table in query.find_all(exp.Table)} | {
        cte.alias for cte in query.find_all(exp.CTE)
    }
    incoming = "incremental_batch"
    while incoming in taken:
        incoming += "_"
    existing = query.args.get("with_")
    query.set("with_", None)
    ctes = list(existing.expressions) if existing else []
    if unit.partition_by:
        predicate = project.windows[unit.window].predicate(unit.partition_by).to_expression()
        # Bound both sides using the same window. Partition columns are immutable merge keys.
        batch_input = "batch_input"
        while batch_input in taken or batch_input == incoming:
            batch_input += "_"
        query = exp.select("*").from_(query.subquery(batch_input)).where(predicate)
        from .rendering import cte_query

        query = cte_query(query)
        inner = query.args.get("with_")
        if inner:
            ctes.extend(inner.expressions)
            query.set("with_", None)
    ctes.append(exp.CTE(this=query, alias=exp.TableAlias(this=exp.to_identifier(incoming))))
    target = exp.to_table(unit.relation or unit.name, dialect=project.dialect).as_("target")
    target.set("alias", exp.TableAlias(this=exp.to_identifier("target")))
    keys = [
        exp.EQ(
            this=exp.column(key, table="target", quoted=True),
            expression=exp.column(key, table="incoming", quoted=True),
        )
        for key in unit.unique_key
    ]
    if unit.partition_by:
        keys.append(
            project.windows[unit.window]
            .predicate(exp.column(unit.partition_by, table="target", quoted=True))
            .to_expression()
        )
    updates = [
        exp.EQ(
            this=exp.column(column, quoted=True),
            expression=exp.column(column, table="incoming", quoted=True),
        )
        for column in columns
        if column not in unit.unique_key
    ]
    actions = []
    if updates:
        actions.append(exp.When(matched=True, then=exp.Update(expressions=updates)))
    actions.append(
        exp.When(
            matched=False,
            then=exp.Insert(
                this=exp.Tuple(expressions=[exp.column(column, quoted=True) for column in columns]),
                expression=exp.Tuple(
                    expressions=[
                        exp.column(column, table="incoming", quoted=True) for column in columns
                    ]
                ),
            ),
        )
    )
    statement = exp.Merge(
        this=target,
        using=exp.Table(
            this=exp.to_identifier(incoming),
            alias=exp.TableAlias(this=exp.to_identifier("incoming")),
        ),
        on=exp.and_(*keys),
        whens=exp.Whens(expressions=actions),
        with_=exp.With(expressions=ctes),
    )
    try:
        return (
            statement.sql(dialect=dialect, pretty=True, unsupported_level=ErrorLevel.RAISE) + ";\n"
        )
    except Exception as error:
        raise SelectJoinError(
            f"Cannot generate incremental SQL for '{unit.name}': {error}"
        ) from error
