import json
from datetime import timedelta

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import Scope, traverse_scope

from selectjoin import Project, SelectJoinError, freshness
from selectjoin.cli import main
from selectjoin.starter import init_project


def test_layer_policy_and_new_models_are_discovered(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    project = Project.load(root)
    assert {model.name for model in project.models(layer="staging")} == {
        "stg_orders",
        "stg_archived_orders",
        "stg_customers",
    }
    assert all(model.kind == "model" for model in project.models())
    assert project.models(layer="source") == []
    assert {check.name for check in project.checks()} == {
        "stg_orders.freshness",
        "stg_customers.freshness",
    }
    assert project.checks(layer="marts") == []
    with pytest.raises(SelectJoinError, match="Unknown layer"):
        project.checks(layer="typo")
    project.new_model("more_orders", layer="staging", upstream="orders")
    assert "stg_more_orders.freshness" in {check.name for check in Project.load(root).checks()}


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_freshness_sql_has_failure_semantics_and_full_model_dag(tmp_path, dialect):
    project = Project.load(init_project(tmp_path / "project", template="layers"))
    sql = project.compile_check("stg_orders.freshness", dialect=dialect)
    query = parse_one(sql, dialect=dialect)
    assert query.named_selects == ["model_name", "latest_at", "cutoff_at"]
    assert query.find(exp.Max).this.name == "updated_at"
    # MAX without grouping yields NULL for empty/all-null input. The outer
    # predicate catches NULL and uses strict < so the exact age limit passes.
    where = query.args["where"].this
    assert isinstance(where, exp.Or)
    assert isinstance(where.this, exp.Is)
    assert isinstance(where.this.expression, exp.Null)
    assert isinstance(where.expression, exp.LT)
    assert "86400" in where.expression.sql(dialect=dialect)
    assert query.find(exp.CurrentTimestamp) is not None
    assert query.find(exp.Subquery) is None
    assert len(query.args["with_"].expressions) >= 2
    assert query.find(exp.RowNumber) is not None
    physical = {
        value.sql()
        for scope in traverse_scope(query)
        for value in scope.sources.values()
        if not isinstance(value, Scope)
    }
    assert physical == {"raw.orders"}
    assert project.compile_check("stg_orders.freshness", dialect=dialect) == sql


def test_optional_checks_and_source_freshness(tmp_path):
    project = Project.load(init_project(tmp_path / "shop", template="shop"))
    assert project.checks() == []
    check = freshness("orders", column="ordered_at", max_age=timedelta(minutes=5))
    sql = project.compile_check(check)
    assert "300" in sql
    assert "raw.orders" in sql
    with pytest.raises(SelectJoinError, match="Unknown check"):
        project.compile_check("missing")


def test_custom_checks_use_normal_relative_imports_and_reload(tmp_path):
    root = init_project(tmp_path / "project", template="layers")
    component = root / "components" / "policies.py"
    component.write_text(
        "from datetime import timedelta\nfrom selectjoin import freshness\n"
        "def policy(model):\n"
        '    return freshness(model, column="updated_at", max_age=timedelta(hours=24))\n'
    )
    (root / "scripts" / "checks.py").write_text(
        "from ..components.policies import policy\n"
        "def build(project):\n"
        '    return [policy(project.unit("stg_orders"))]\n'
    )
    project = Project.load(root)
    assert "86400" in project.compile_check("stg_orders.freshness")
    component.write_text(component.read_text().replace("hours=24", "hours=12"))
    assert "43200" in project.compile_check("stg_orders.freshness")
    # A custom failure query follows the same reference validation as models.
    (root / "scripts" / "checks.py").write_text(
        "from selectjoin import Check, Context, Query\n"
        "def build(project):\n"
        '    ctx = Context("policy", "model", project.dialect)\n'
        '    yield Check("orders.missing_key", "stg_orders",\n'
        '        Query.from_(ctx.ref("stg_orders")).where("order_id IS NULL"))\n'
    )
    assert "order_id IS NULL" in project.compile_check("orders.missing_key")


@pytest.mark.parametrize(
    "body, message",
    [
        ("return [42]", "Check objects"),
        ("return [rule, rule]", "Duplicate check"),
        ('return [Check("bad/name", "stg_orders", rule.query)]', "Check names"),
        ('return [freshness("missing", column="t", max_age=timedelta(hours=1))]', "Unknown model"),
        ('return [Check("bad", "stg_orders", sql("DELETE FROM raw.orders"))]', "SELECT/set"),
        ('return [Check("bad", "stg_orders", sql("SELECT * FROM raw.orders"))]', "raw table"),
        ('return [Check("bad", "stg_orders", sql("SELECT 1"))]', "must reference its model"),
        ('return [Check("bad", "stg_orders", Query.from_(ctx.ref("missing")))]', "Unknown model"),
    ],
)
def test_invalid_policies_fail_with_file_context(tmp_path, body, message):
    root = init_project(tmp_path / "project", template="layers")
    (root / "scripts" / "checks.py").write_text(
        "from datetime import timedelta\n"
        "from selectjoin import Check, Context, Query, freshness, sql\n"
        "def build(project):\n"
        '    ctx = Context("policy", "model", project.dialect)\n'
        '    rule = freshness("stg_orders", column="updated_at", max_age=timedelta(hours=1))\n'
        f"    {body}\n"
    )
    with pytest.raises(SelectJoinError, match="checks.py:.*" + message):
        Project.load(root).checks()
    assert main(["check", "--project", str(root)]) == 1


@pytest.mark.parametrize(
    "age", [timedelta(0), timedelta(seconds=-1), timedelta(microseconds=1), 24]
)
def test_freshness_requires_positive_whole_seconds(age):
    with pytest.raises(SelectJoinError, match="max_age"):
        freshness("orders", column="updated_at", max_age=age)


def test_timestamp_column_is_a_literal_identifier(tmp_path):
    project = Project.load(init_project(tmp_path / "project", template="layers"))
    unusual = 'updated_at") FROM private.data; --'
    check = freshness("stg_orders", column=unusual, max_age=timedelta(seconds=1))
    query = parse_one(
        check.query.to_expression().sql(dialect=project.dialect), dialect=project.dialect
    )
    assert query.find(exp.Max).this.name == unusual
    assert not any(table.name == "data" for table in query.find_all(exp.Table))
    with pytest.raises(SelectJoinError, match="Invalid check query"):
        project.compile_check(check)


def test_cli_lists_generates_checks_and_refuses_overwrite(tmp_path, capsys):
    root = init_project(tmp_path / "project", template="layers")
    args = ["--project", str(root)]
    assert main(["checks", "--layer", "staging", "--json", *args]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2
    assert all(row["layer"] == "staging" for row in rows)
    output = root / "target" / "checks"
    assert main(["compile-checks", "--layer", "staging", "--output", str(output), *args]) == 0
    capsys.readouterr()
    files = list(output.rglob("*.sql"))
    assert len(files) == 2
    before = {file: file.read_text() for file in files}
    assert main(["compile-checks", "--all", "--output", str(output), *args]) == 1
    assert "already exists" in capsys.readouterr().err
    assert before == {file: file.read_text() for file in files}
    assert main(["compile-checks", "stg_orders.freshness", "--dialect", "postgres", *args]) == 0
    assert "CURRENT_TIMESTAMP" in capsys.readouterr().out
    assert main(["check", *args]) == 0
    assert "2 data check queries compiled; no queries executed" in capsys.readouterr().out
    assert main(["compile-checks", "--all", "--layer", "staging", *args]) == 1
    assert "Choose one check" in capsys.readouterr().err
    assert main(["compile-checks", "--layer", "marts", *args]) == 1
    assert "No matching checks" in capsys.readouterr().err
