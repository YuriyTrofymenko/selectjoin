"""Verify direct authoring and named boundaries against SELECT-only fixtures."""

import sqlite3

import pytest
from sqlglot import exp, parse_one

from selectjoin import Context, Project, Query, SelectJoinError, Table, ref
from selectjoin.rendering import cte_query


def items():
    context = Context("input", "source", "duckdb")
    return Table(context.table("items", schema={"id": "INT", "status": "TEXT", "amount": "INT"}))


def execute(query, **fixtures):
    tree = parse_one(query) if isinstance(query, str) else query.to_expression()
    for name, values in fixtures.items():
        rows = [
            exp.select(*[exp.convert(value).as_(key) for key, value in row.items()])
            for row in values
        ]
        fixture = rows[0]
        for row in rows[1:]:
            fixture = fixture.union(row, distinct=False)
        tree = tree.with_(name, as_=fixture)
    with sqlite3.connect(":memory:") as connection:
        return connection.execute(cte_query(tree).sql(dialect="sqlite")).fetchall()


VALUES = [
    {"id": 1, "status": " Complete ", "amount": 5},
    {"id": 2, "status": "   ", "amount": 20},
    {"id": 3, "status": None, "amount": 0},
]


def test_direct_table_transformations_and_scoped_columns_are_immutable():
    source = items().alias("i")
    cleaned = (
        source.where(source.amount > 0).normalize_text("status").fill_missing({"status": "unknown"})
    )
    assert execute(cleaned, items=VALUES) == [(1, "complete", 5), (2, "unknown", 20)]
    selected = source.select(source.id, status=source.status.normalize_text())
    assert execute(selected, items=VALUES) == [(1, "complete"), (2, None), (3, None)]
    derived = source.derive(increased=source.amount + 1).where(lambda rows: rows.c.increased > 10)
    assert execute(derived, items=VALUES) == [(2, "   ", 20, 21)]
    assert source.to_expression().sql() == "items AS i"


def test_direct_table_operations_obey_call_order():
    source = items()
    first = source.order_by(source.id).limit(1)
    assert execute(first.where(lambda rows: rows.c.id > 1), items=VALUES) == []
    assert execute(source.where(source.id > 1).order_by("id").limit(1), items=VALUES) == [
        (2, "   ", 20)
    ]
    grouped = source.aggregate(by=source.status, total=source.amount.sum())
    assert set(execute(grouped, items=VALUES)) == {(" Complete ", 5), ("   ", 20), (None, 0)}


@pytest.mark.parametrize("callback", [False, True])
def test_direct_table_joins_accept_another_table(callback):
    left, right = items().alias("l"), items().alias("r")
    on = (
        (lambda left_rows, right_rows: left_rows.id == right_rows.id)
        if callback
        else left.id == right.id
    )
    query = left.join(right, on=on, columns={"id": left.id, "amount": right.amount})
    assert execute(query, items=VALUES) == [(1, 5), (2, 20), (3, 0)]
    with pytest.raises(SelectJoinError, match="self-join"):
        left.join(left, on=left.id == left.id)


def test_named_steps_preserve_boundaries_names_and_original_query():
    base = items().order_by("id")
    query = (
        base.named("ordered_items")
        .limit(2)
        .named("first_two")
        .where(lambda rows: rows.c.id > 1)
        .named("filtered_items")
    )
    tree = parse_one(query.sql())
    names = [cte.alias for cte in tree.args["with_"].expressions]
    assert names.index("ordered_items") < names.index("first_two") < names.index("filtered_items")
    assert execute(query, items=VALUES) == [(2, "   ", 20)]
    assert base.to_expression().find(exp.Limit) is None
    assert "first_two" not in base.sql()


def test_identical_branches_keep_explicit_names_and_duplicate_rows():
    source = items()
    query = source.named("first_branch").union(source.named("second_branch"), distinct=False)
    names = [cte.alias for cte in parse_one(query.sql()).args["with_"].expressions]
    assert "first_branch" in names and "second_branch" in names
    assert execute(query, items=VALUES) == [tuple(row.values()) for row in VALUES] * 2


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_component_stage_names_across_models_have_safe_unique_ctes(dialect):
    project = Project(dialect=dialect)
    schema = {"id": "INT", "status": "TEXT", "amount": "INT"}
    project.add_source("input", "items", schema=schema)
    project.add_source("other_input", "other_items", schema=schema)
    project.add_model("first", lambda: ref("input").normalize_text("status").named("normalized"))
    project.add_model(
        "second", lambda: ref("other_input").normalize_text("status").named("normalized")
    )
    project.add_model("combined", lambda: ref("first").union(ref("second"), distinct=False))
    compiled = project.compile("combined")
    names = [cte.alias for cte in parse_one(compiled, dialect=dialect).args["with_"].expressions]
    assert len(names) == len(set(names))
    assert "normalized" in names and "normalized_2" in names
    assert list(project.columns("combined")) == list(schema)
    assert (
        execute(compiled, items=VALUES, other_items=VALUES)
        == [(1, "complete", 5), (2, None, 20), (3, None, 0)] * 2
    )


def test_named_step_collision_with_model_reference_preserves_both():
    project = Project()
    project.add_source("input", "items", schema={"id": "INT", "status": "TEXT", "amount": "INT"})
    project.add_model("output", lambda: ref("input").named("input"))
    compiled = project.compile("output")
    names = [cte.alias for cte in parse_one(compiled).args["with_"].expressions]
    assert "input" in names and "input_model_1" in names
    assert execute(compiled, items=VALUES) == [tuple(row.values()) for row in VALUES]


def test_named_stages_keep_local_cte_bindings_in_independent_branches():
    def branch(number):
        stage = Query.from_("local").named("clean")
        enclosing = Query.from_(stage.as_("wrapped")).with_(
            "local", as_=exp.select(exp.convert(number).as_("id"))
        )
        return Query.from_(enclosing.as_("outer_query")).select("id")

    query = branch(1).union(branch(2), distinct=False)
    assert execute(query) == [(1,), (2,)]


@pytest.mark.parametrize("name", ["bad name", "__sj_private", "", "x.y"])
def test_invalid_stage_names_are_rejected(name):
    with pytest.raises(SelectJoinError, match="aliases"):
        items().named(name)
