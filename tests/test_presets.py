"""Result checks use SELECT-only inline fixtures, without creating database tables."""

import sqlite3
from pathlib import Path

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify

from selectjoin import Project, Relation, SelectJoinError, presets, relation, row_number, select
from selectjoin import functions as fn
from selectjoin.rendering import cte_query


def results(query, **fixtures):
    tree = query.to_expression()
    for name, (columns, rows) in fixtures.items():
        selects = [
            exp.select(
                *[
                    exp.convert(value).as_(column, quoted=True)
                    for column, value in zip(columns, row)
                ]
            )
            for row in rows
        ]
        fixture = selects[0]
        for item in selects[1:]:
            fixture = fixture.union(item, distinct=False)
        tree = tree.with_(name, as_=fixture)
    sql = cte_query(tree).sql(dialect="sqlite")
    # Only SELECT queries are executed; all input rows are query literals.
    with sqlite3.connect(":memory:") as connection:
        cursor = connection.execute(sql)
        return [column[0] for column in cursor.description], cursor.fetchall()


def orders():
    return relation(
        "orders",
        schema={
            "id": "INT",
            "customer_id": "INT",
            "status": "TEXT",
            "amount": "INT",
            "updated_at": "INT",
        },
    )


ORDER_ROWS = [
    (1, 10, " Complete ", 5, 1),
    (1, 10, " COMPLETE ", 8, 2),
    (2, 20, "   ", None, 1),
    (3, None, None, 0, 1),
]
ORDER_COLUMNS = ["id", "customer_id", "status", "amount", "updated_at"]


def test_explicit_text_operations_do_only_the_named_change():
    columns = ["id", "status"]
    rows = [(1, " Ab C "), (2, ""), (3, None), (4, "   "), (5, "\t Ab \n")]
    base = relation("texts", schema={"id": "INT", "status": "TEXT"})
    fixture = {"texts": (columns, rows)}
    cases = [
        (base.trim_spaces("status"), ["Ab C", "", None, "", "\t Ab \n"]),
        (base.lowercase_text("status"), [" ab c ", "", None, "   ", "\t ab \n"]),
        (base.uppercase_text("status"), [" AB C ", "", None, "   ", "\t AB \n"]),
        (base.replace_empty_strings_with_null("status"), [" Ab C ", None, None, "   ", "\t Ab \n"]),
        (base.replace_nulls({"status": "unknown"}), [" Ab C ", "", "unknown", "   ", "\t Ab \n"]),
    ]
    for query, expected in cases:
        names, actual = results(query, **fixture)
        assert names == columns
        assert [row[1] for row in actual] == expected
    composed = (
        base.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .replace_nulls({"status": "unknown"})
    )
    assert results(composed, **fixture)[1] == [
        (1, "ab c"),
        (2, "unknown"),
        (3, "unknown"),
        (4, "unknown"),
        (5, "\t ab \n"),
    ]
    assert results(base, **fixture)[1] == rows


def test_explicit_names_work_on_tables_fields_functions_and_sql_queries():
    base = orders()
    named = base.cte("named_orders")
    cleaned = (
        named.trim_spaces("status")
        .lowercase_text("status")
        .replace_empty_strings_with_null("status")
        .replace_nulls({"status": "unknown"})
    )
    assert results(cleaned, orders=(ORDER_COLUMNS, ORDER_ROWS))[1][2][2] == "unknown"
    query = base.select(
        "id",
        status=base.c.status.trim_spaces()
        .lowercase_text()
        .replace_empty_strings_with_null()
        .replace_nulls("unknown"),
    )
    functional = presets.replace_nulls(
        presets.replace_empty_strings_with_null(
            presets.lowercase_text(presets.trim_spaces(base, "status"), "status"), "status"
        ),
        {"status": "unknown"},
    )
    assert results(query, orders=(ORDER_COLUMNS, ORDER_ROWS))[1] == [
        (row[0], row[2]) for row in results(functional, orders=(ORDER_COLUMNS, ORDER_ROWS))[1]
    ]
    sql_block = select("id", "status").from_(named).trim_spaces("status").uppercase_text("status")
    assert results(sql_block, orders=(ORDER_COLUMNS, ORDER_ROWS))[1][0] == (1, "COMPLETE")
    for dialect in ("duckdb", "postgres"):
        for value in (
            fn.trim_spaces(" X "),
            fn.lowercase_text(" X "),
            fn.uppercase_text(" x "),
            fn.replace_empty_strings_with_null(""),
            fn.replace_nulls(None, "fallback"),
        ):
            assert parse_one(value.sql(dialect=dialect), read=dialect)


def test_explicit_row_operations_preserve_compatibility_and_matching_semantics():
    base = orders().limit(2)
    explicit = base.keep_first_row_per_key(by="id", order_by=["updated_at DESC", "amount DESC"])
    assert results(explicit, orders=(ORDER_COLUMNS, ORDER_ROWS))[1] == [ORDER_ROWS[1]]
    assert (
        explicit.sql()
        == base.deduplicate(by="id", order_by=["updated_at DESC", "amount DESC"]).sql()
    )
    other = relation("keys", schema={"customer_id": "INT"})
    fixtures = {
        "orders": (ORDER_COLUMNS, ORDER_ROWS),
        "keys": (["customer_id"], [(10,), (10,), (None,)]),
    }
    assert (
        results(orders().keep_rows_matching(other, on="customer_id"), **fixtures)[1]
        == ORDER_ROWS[:2]
    )
    assert (
        results(orders().exclude_rows_matching(other, on="customer_id"), **fixtures)[1]
        == ORDER_ROWS[2:]
    )
    assert orders().replace_nulls({"amount": 0}).sql() == orders().fill_missing({"amount": 0}).sql()


@pytest.mark.parametrize(
    "method, args",
    [
        ("trim_spaces", ("missing",)),
        ("lowercase_text", ("missing",)),
        ("uppercase_text", ("missing",)),
        ("replace_empty_strings_with_null", ("missing",)),
    ],
)
def test_explicit_text_names_report_unknown_columns(method, args):
    with pytest.raises(SelectJoinError, match=f"{method}: unknown output"):
        getattr(orders(), method)(*args)


def test_cleaning_composes_in_order_and_preserves_input():
    base = orders()
    cleaned = (
        base.normalize_text("status")
        .fill_missing({"status": "unknown", "amount": 0})
        .cast_columns({"amount": "DOUBLE"})
        .rename_columns({"amount": "revenue"})
        .drop_columns("updated_at")
        .where(lambda row: row.c.revenue >= 0)
    )
    columns, rows = results(cleaned, orders=(ORDER_COLUMNS, ORDER_ROWS))
    assert columns == ["id", "customer_id", "status", "revenue"]
    assert rows == [
        (1, 10, "complete", 5.0),
        (1, 10, "complete", 8.0),
        (2, 20, "unknown", 0.0),
        (3, None, "unknown", 0.0),
    ]
    assert results(base, orders=(ORDER_COLUMNS, ORDER_ROWS))[1] == ORDER_ROWS
    # Reversing the operations deliberately has different semantics for blanks.
    reverse = base.fill_missing({"status": "unknown"}).normalize_text("status")
    assert results(reverse, orders=(ORDER_COLUMNS, ORDER_ROWS))[1][2][2] is None


def test_deduplication_preserves_prior_limit_and_uses_tie_breakers():
    base = orders().limit(2)
    cleaned = base.deduplicate(by="id", order_by=["updated_at DESC", "amount DESC"])
    assert results(cleaned, orders=(ORDER_COLUMNS, ORDER_ROWS))[1] == [ORDER_ROWS[1]]
    tied = [(1, 10, "a", 5, 1), (1, 10, "b", 9, 1)]
    assert results(
        orders().deduplicate(by="id", order_by=["updated_at DESC", "amount DESC"]),
        orders=(ORDER_COLUMNS, tied),
    )[1] == [tied[1]]
    assert cleaned.to_expression().named_selects == ORDER_COLUMNS


@pytest.mark.parametrize(
    "exclude, expected",
    [(False, [ORDER_ROWS[0], ORDER_ROWS[1]]), (True, [ORDER_ROWS[2], ORDER_ROWS[3]])],
)
def test_matching_handles_duplicate_matches_and_null_keys(exclude, expected):
    customers = relation("customers", schema={"key": "INT"})
    operation = orders().exclude_matching if exclude else orders().keep_matching
    query = operation(customers, on={"customer_id": "key"})
    _, rows = results(
        query, orders=(ORDER_COLUMNS, ORDER_ROWS), customers=(["key"], [(10,), (10,), (None,)])
    )
    assert rows == expected


def test_composite_matching_and_repeated_matching_keep_scope():
    base = relation("items", schema={"a": "INT", "b": "INT"})
    other = relation("allowed", schema={"a": "INT", "b": "INT"})
    query = base.keep_matching(other, on=("a", "b")).exclude_matching(other.limit(1), on="b")
    _, rows = results(
        query, items=(["a", "b"], [(1, 1), (1, 2), (2, 1)]), allowed=(["a", "b"], [(1, 1), (1, 2)])
    )
    assert rows == [(1, 2)]


def test_field_presets_quote_literals_and_avoid_integer_division():
    base = relation("input", schema={"label": "TEXT", "numerator": "INT", "denominator": "INT"})
    query = base.select(
        label=lambda row: row.c.label.normalize_text(case="upper").fill_missing("O'Reilly"),
        ratio=lambda row: row.c.numerator.safe_divide(row.c.denominator),
    )
    _, rows = results(
        query,
        input=(
            ["label", "numerator", "denominator"],
            [("  a  ", 1, 2), (" ", 1, 0), (None, 1, None)],
        ),
    )
    assert rows == [("A", 0.5), ("O'Reilly", None), ("O'Reilly", None)]


def test_atomic_rename_and_unusual_identifiers_are_literal_names():
    base = relation("input", schema={"a": "INT", "b": "INT", "a.b": "TEXT"})
    query = base.rename_columns({"a": "b", "b": "a"}).fill_missing({"a.b": "O'Reilly"})
    assert results(query, input=(["a", "b", "a.b"], [(1, 2, None)])) == (
        ["b", "a", "a.b"],
        [(1, 2, "O'Reilly")],
    )


def test_user_recipe_is_parameterized_and_reusable_as_a_function_or_apply():
    def clean(query, *, fallback):
        return presets.fill_missing(presets.normalize_text(query, "status"), {"status": fallback})

    direct = clean(orders(), fallback="unknown")
    applied = orders().apply(clean, fallback="unknown")
    assert isinstance(applied, Relation)
    assert results(direct, orders=(ORDER_COLUMNS, ORDER_ROWS)) == results(
        applied, orders=(ORDER_COLUMNS, ORDER_ROWS)
    )


@pytest.mark.parametrize(
    "operation, message",
    [
        (lambda q: q.rename_columns({"id": "amount"}), "duplicate"),
        (lambda q: q.rename_columns({"missing": "name"}), "unknown output"),
        (lambda q: q.rename_columns({"id": ""}), "destination"),
        (lambda q: q.drop_columns(*ORDER_COLUMNS), "at least one"),
        (lambda q: q.drop_columns("id", "id"), "distinct"),
        (lambda q: q.cast_columns({"amount": None}), "type names"),
        (lambda q: q.fill_missing({}), "non-empty mapping"),
        (lambda q: q.fill_missing({"missing": 0}), "unknown output"),
        (lambda q: q.normalize_text("status", case="title"), "case must"),
        (lambda q: q.deduplicate(by="missing", order_by="id"), "unknown output"),
        (lambda q: q.deduplicate(by="id", order_by="missing DESC"), "unknown output"),
        (lambda q: q.deduplicate(by="id", order_by=None), "explicit row ordering"),
        (lambda q: q.deduplicate(by="id", order_by=[]), "explicit row ordering"),
        (lambda q: q.keep_matching(q, on=None), "column names"),
        (lambda q: q.keep_matching(q, on={"id": "missing"}), "unknown output"),
    ],
)
def test_presets_reject_ambiguous_or_invalid_requests(operation, message):
    with pytest.raises(SelectJoinError, match=message):
        operation(orders())


def test_unknown_schema_has_a_clear_recovery_path():
    raw = relation("orders")
    with pytest.raises(SelectJoinError, match=r"select.*pipeline.*schema"):
        raw.rename_columns({"amount": "revenue"})
    renamed = raw.select("amount").rename_columns({"amount": "revenue"})
    assert renamed.to_expression().named_selects == ["revenue"]
    # Derive/star wrappers with explicit inputs retain discoverable outputs.
    assert orders().derive(net=lambda row: row.c.amount - 1).drop_columns("net")


def test_deduplication_treats_dotted_keys_as_names_and_groups_nulls():
    base = relation("items", schema={"key.name": "INT", "sequence": "INT"})
    query = base.deduplicate(by="key.name", order_by=base.c.sequence.desc())
    _, rows = results(query, items=(["key.name", "sequence"], [(None, 1), (None, 2), (1, 3)]))
    assert set(rows) == {(None, 2), (1, 3)}


def test_sql_block_can_be_converted_to_an_ordered_pipeline():
    base = select("id", "amount").from_("items").limit(2)
    pipeline = base.pipeline().where(lambda row: row.c.amount > 5)
    _, rows = results(pipeline, items=(["id", "amount"], [(1, 1), (2, 10), (3, 20)]))
    assert rows == [(2, 10)]
    with pytest.raises(SelectJoinError, match="unqualified output columns"):
        orders().fill_missing({"amount": exp.column("amount", table="old_input")})


def test_distinct_keeps_sql_query_methods_and_join_validation():
    query = select("id").from_("orders").distinct().qualify(row_number().over() == 1)
    assert "ROW_NUMBER" in query.sql(dialect="postgres")
    with pytest.raises(SelectJoinError, match="requires on"):
        select("id").from_("orders").distinct().join("customers")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_generated_sql_resolves_all_scopes_in_supported_dialects(dialect):
    query = (
        orders()
        .normalize_text("status")
        .fill_missing({"amount": 0})
        .deduplicate(by="id", order_by="updated_at DESC")
        .keep_matching(relation("customers", schema={"id": "INT"}), on={"customer_id": "id"})
    )
    tree = parse_one(query.sql(dialect=dialect), read=dialect)
    qualify(
        tree,
        dialect=dialect,
        schema={"orders": {name: "INT" for name in ORDER_COLUMNS}, "customers": {"id": "INT"}},
    )


def test_project_example_tracks_dependencies_and_compiles():
    project = Project.load(Path(__file__).resolve().parents[1] / "examples/presets")
    assert project.unit("eligible_orders").dependencies == {"cleaned_orders", "customers"}
    assert project.inspect("eligible_orders")["columns"]["amount"] != "UNKNOWN"
    for dialect in ("duckdb", "postgres"):
        assert parse_one(project.compile("eligible_orders", dialect=dialect), read=dialect)
    with pytest.raises(SelectJoinError, match="Project.compile"):
        from selectjoin import Context

        Context("test", "model", "duckdb").query("orders").sql()
