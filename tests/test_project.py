import os
import sys

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import Scope, traverse_scope

from selectjoin import Project, SelectJoinError, column, literal, sql, sum_if
from selectjoin.api import reference_name
from selectjoin.starter import init_project


@pytest.fixture
def project_root(tmp_path):
    (tmp_path / "sources").mkdir()
    (tmp_path / "models").mkdir()
    (tmp_path / "selectjoin.toml").write_text('dialect = "duckdb"\n')
    put(
        tmp_path,
        "sources/raw.py",
        """from selectjoin import source, select
@source
def build(ctx):
    return select("id", "amount").from_(ctx.table("warehouse.orders"))
""",
    )
    return tmp_path


def put(root, name, text):
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


def model_from(root, name, reference):
    put(
        root,
        f"models/{name}.py",
        f"""from selectjoin import model, select
@model
def build(ctx):
    return select("*").from_(ctx.ref({reference!r}))
""",
    )


def test_starter_compiles_complete_query_and_graph(tmp_path):
    root = init_project(tmp_path / "shop", template="shop")
    project = Project.load(root)
    assert project.related("customer_revenue", "upstream") == [
        "completed_orders",
        "customers",
        "orders",
    ]
    assert project.related("customer_revenue", "upstream", direct=True) == [
        "completed_orders",
        "customers",
    ]
    assert project.related("orders", "downstream") == [
        "completed_orders",
        "customer_revenue",
        "high_value_customers",
    ]
    assert project.related("orders", "downstream", direct=True) == ["completed_orders"]
    query = parse_one(project.compile("high_value_customers"), dialect="duckdb")
    ctes = query.args["with_"].expressions
    assert len(ctes) == 4
    assert len({cte.alias for cte in ctes}) == 4
    # Every generated model reference resolves to a CTE; only declared raw
    # physical tables remain unresolved by SQL scope analysis.
    raw = [
        value.sql()
        for scope in traverse_scope(query)
        for value in scope.sources.values()
        if not isinstance(value, Scope)
    ]
    assert sorted(raw) == ["raw.customers", "raw.orders"]
    assert query.find(exp.Join) is not None
    assert query.find(exp.Case) is not None
    assert project.units["orders"].dependencies == frozenset()
    assert "__sj_" not in project.compile("orders")
    # Output is deterministic and compilation never modifies stored query trees.
    assert project.compile("high_value_customers") == project.compile("high_value_customers")
    assert project.units["high_value_customers"].query.args.get("with_") is None


def test_missing_ref_and_cycle_report_path(project_root):
    model_from(project_root, "a", "missing")
    with pytest.raises(SelectJoinError, match="'a' references unknown unit 'missing'"):
        Project.load(project_root)
    model_from(project_root, "a", "b")
    model_from(project_root, "b", "a")
    with pytest.raises(SelectJoinError, match="a -> b -> a"):
        Project.load(project_root)


@pytest.mark.parametrize(
    "query",
    [
        'select("*").from_(ctx.table("secret.orders"))',
        'select("*").from_("secret.orders")',
        'ctx.sql("WITH x AS (SELECT * FROM secret.orders) SELECT * FROM x")',
        'ctx.sql("SELECT * FROM (SELECT * FROM secret.orders) AS x")',
        'select("*").from_(ctx.ref("raw")).join("secret.orders", on="1=1")',
        'Query.from_("secret.orders").select("*")',
    ],
)
def test_model_cannot_bypass_source_rule(project_root, query):
    put(
        project_root,
        "models/bad.py",
        f"""from selectjoin import Query, model, select
@model
def build(ctx):
    return {query}
""",
    )
    with pytest.raises(SelectJoinError, match="raw table"):
        Project.load(project_root)


def test_source_cannot_reference_model_or_source(project_root):
    put(
        project_root,
        "sources/bad.py",
        """from selectjoin import source, select
@source
def build(ctx):
    return select("*").from_(ctx.ref("raw"))
""",
    )
    with pytest.raises(SelectJoinError, match="cannot reference 'raw'"):
        Project.load(project_root)


def test_local_cte_windows_union_and_shared_upstream(project_root):
    put(
        project_root,
        "models/windowed.py",
        """from selectjoin import model, select
@model
def build(ctx):
    inner = select("id", "amount", "ROW_NUMBER() OVER (ORDER BY amount DESC) AS rn")
    inner = inner.from_(ctx.ref("raw"))
    return select("id", "amount").from_("ranked").with_("ranked", as_=inner).where("rn = 1")
""",
    )
    put(
        project_root,
        "models/combined.py",
        """from selectjoin import model, select
@model
def build(ctx):
    return select("id", "amount").from_(ctx.ref("windowed")).union(
        select("id", "amount").from_(ctx.ref("raw")), distinct=False
    )
""",
    )
    project = Project.load(project_root)
    query = parse_one(project.compile("combined"), dialect="duckdb")
    assert isinstance(query, exp.Union)
    assert query.find(exp.Window) is not None
    assert [cte.alias for cte in query.args["with_"].expressions] == [
        "raw",
        "ranked",
        "windowed",
    ]
    windowed = parse_one(project.compile("windowed"), dialect="duckdb")
    assert [cte.alias for cte in windowed.args["with_"].expressions] == [
        "raw",
        "ranked",
    ]
    assert Project.load(project_root).compile("combined", dialect="postgres")


def test_unused_ref_does_not_add_dependency(project_root):
    put(
        project_root,
        "models/a.py",
        """from selectjoin import model, select
@model
def build(ctx):
    unused = ctx.ref("does_not_exist")
    return select("*").from_(ctx.ref("raw"))
""",
    )
    assert Project.load(project_root).units["a"].dependencies == {"raw"}


def test_duplicate_names_and_wrong_builder(project_root):
    model_from(project_root, "raw", "raw")
    with pytest.raises(SelectJoinError, match="Duplicate name 'raw'"):
        Project.load(project_root)
    (project_root / "models/raw.py").unlink()
    put(
        project_root,
        "models/bad.py",
        """from selectjoin import model
@model
def build(ctx):
    return "SELECT * FROM warehouse.orders"
""",
    )
    with pytest.raises(SelectJoinError, match="must return a SQLGlot"):
        Project.load(project_root)


def test_project_helpers_are_isolated_and_reload_without_stale_bytecode(tmp_path):
    first = init_project(tmp_path / "first", template="shop")
    second = init_project(tmp_path / "second", template="shop")
    helper = first / "components/filters.py"
    original = helper.read_text()
    timestamp = helper.stat().st_mtime_ns
    assert "completed" in Project.load(first).compile("completed_orders")
    helper.write_text(original.replace('"completed"', '"cancelled"'))
    os.utime(helper, ns=(timestamp, timestamp))
    assert "cancelled" in Project.load(first).compile("completed_orders")
    assert "\"status\" = 'completed'" in Project.load(second).compile("completed_orders")
    unit = first / "models/high_value_customers.py"
    timestamp = unit.stat().st_mtime_ns
    Project.load(first)
    unit.write_text(unit.read_text().replace("1000", "2000"))
    os.utime(unit, ns=(timestamp, timestamp))
    assert '"total_revenue" >= 2000' in Project.load(first).compile("high_value_customers")
    assert not any(name.startswith("_selectjoin_project_") for name in sys.modules)


def test_nested_names_do_not_collide(project_root):
    model_from(project_root, "a/b", "raw")
    model_from(project_root, "a_b", "raw")
    put(
        project_root,
        "models/combined.py",
        """from selectjoin import model, select
@model
def build(ctx):
    return select("*").from_(ctx.ref("a.b")).union(
        select("*").from_(ctx.ref("a_b"))
    )
""",
    )
    project = Project.load(project_root)
    assert "a.b" in project.units
    query = parse_one(project.compile("combined"))
    aliases = [cte.alias for cte in query.args["with_"].expressions]
    assert len(aliases) == len(set(aliases)) == 3


@pytest.mark.parametrize(
    "query, message",
    [
        ("select()", "at least one projection"),
        ('ctx.sql("SELECT 1 INTO copy")', "without writes"),
        ('ctx.sql("SELECT 1; SELECT 2")', "exactly one"),
        ('select("1").with_("__sj_bad", as_=select("2"))', "reserved"),
    ],
)
def test_invalid_model_query(project_root, query, message):
    put(
        project_root,
        "models/bad.py",
        f"""from selectjoin import model, select
@model
def build(ctx):
    return {query}
""",
    )
    with pytest.raises(SelectJoinError, match=message):
        Project.load(project_root)


def test_literals_and_components_build_ast_without_template_escaping():
    predicate = column("status").eq(literal("O'Reilly"))
    metric = sum_if(column("amount"), predicate)
    assert metric.sql(dialect="postgres") == (
        "SUM(CASE WHEN status = 'O''Reilly' THEN amount ELSE 0 END)"
    )
    assert literal(None).sql() == "NULL"
    assert sql("SELECT 1", dialect="postgres").sql() == "SELECT 1"


def test_missing_config_bad_dialect_and_missing_dirs(tmp_path):
    with pytest.raises(SelectJoinError, match="No selectjoin.toml"):
        Project.load(tmp_path)
    put(tmp_path, "selectjoin.toml", 'dialect = "nonsense"')
    with pytest.raises(SelectJoinError, match="Invalid dialect"):
        Project.load(tmp_path)
    put(tmp_path, "selectjoin.toml", 'dialect = "duckdb"')
    with pytest.raises(SelectJoinError, match="Missing sources directory"):
        Project.load(tmp_path)


def test_duplicate_relation_aliases_are_rejected(project_root):
    put(
        project_root,
        "models/bad.py",
        """from selectjoin import model, select
@model
def build(ctx):
    return select("*").from_(ctx.ref("raw", alias="r")).join(
        ctx.ref("raw", alias="r"), on="1=1"
    )
""",
    )
    with pytest.raises(SelectJoinError, match="Alias already used: r"):
        Project.load(project_root)


def test_long_unit_names_produce_bounded_distinct_identifiers(project_root):
    first = "revenue_" * 9 + "one"
    second = "revenue_" * 9 + "two"
    model_from(project_root, first, "raw")
    model_from(project_root, second, "raw")
    model_from(project_root, "downstream", first)
    project = Project.load(project_root)
    query = parse_one(project.compile("downstream", dialect="postgres"))
    aliases = [cte.alias for cte in query.args["with_"].expressions]
    assert all(len(alias) <= 63 for alias in aliases)
    assert reference_name(first) != reference_name(second)
