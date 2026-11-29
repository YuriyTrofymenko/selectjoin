"""Scoped, typed SQL function extensions with compilation-time dialect dispatch."""

import re
from dataclasses import dataclass
from uuid import uuid4

from sqlglot import Dialect, exp

from .api import SelectJoinError
from .relation import Expr, expression


def function_name(name):
    if not isinstance(name, str) or not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*", name
    ):
        raise SelectJoinError("SQL function names must be dot-separated identifiers.")
    return name


@dataclass(frozen=True)
class FunctionSpec:
    name: str
    builder: object = None
    implementations: tuple = ()
    min_args: int = 0
    max_args: int | None = None
    returns: str | None = None
    aggregate: bool = False
    owner: str = ""


class FunctionRegistry:
    """Create one registry per application/plugin; registration has no global side effects."""

    def __init__(self):
        self._functions = {}
        self._identity = uuid4().hex

    def register(
        self,
        name,
        builder=None,
        *,
        arity=None,
        min_args=0,
        max_args=None,
        returns=None,
        dialects=None,
        aggregate=False,
    ):
        function_name(name)
        if name in self._functions:
            raise SelectJoinError(f"Function {name!r} is already registered.")
        if arity is not None:
            min_args = max_args = arity
        if (
            type(min_args) is not int
            or min_args < 0
            or (max_args is not None and (type(max_args) is not int or max_args < min_args))
        ):
            raise SelectJoinError(
                "Function arity must be a non-negative integer or valid min/max bounds."
            )
        implementations = dict(dialects or {})
        if (builder is not None and not callable(builder)) or any(
            not isinstance(key, str) or not callable(value)
            for key, value in implementations.items()
        ):
            raise SelectJoinError("Function implementations must be callable expression builders.")
        for key in implementations:
            try:
                Dialect.get_or_raise(key)
            except ValueError as error:
                raise SelectJoinError(f"Invalid function dialect {key!r}.") from error
        if type(aggregate) is not bool:
            raise SelectJoinError("aggregate must be a boolean.")
        if returns is not None:
            try:
                exp.DataType.build(returns)
            except Exception as error:
                raise SelectJoinError(f"Invalid function return type: {returns!r}.") from error
        self._functions[name] = FunctionSpec(
            name,
            builder,
            tuple(implementations.items()),
            min_args,
            max_args,
            returns,
            aggregate,
            self._identity,
        )
        return self

    def functions(self) -> tuple[FunctionSpec, ...]:
        return tuple(self._functions.values())

    def call(self, name, *values) -> Expr:
        if name not in self._functions:
            raise SelectJoinError(f"Unknown registered function {name!r}.")
        spec = self._functions[name]
        if len(values) < spec.min_args or (
            spec.max_args is not None and len(values) > spec.max_args
        ):
            raise SelectJoinError(
                f"Function {name!r} received {len(values)} arguments; expected "
                f"{spec.min_args}..{spec.max_args if spec.max_args is not None else 'many'}."
            )
        node = (exp.AnonymousAggFunc if spec.aggregate else exp.Anonymous)(
            this=name, expressions=[expression(value) for value in values]
        )
        node.meta["selectjoin_function"] = spec
        if spec.returns:
            node = exp.Cast(this=node, to=exp.DataType.build(spec.returns))
        return Expr(node)

    def __getattr__(self, name):
        if name.startswith("_") or name not in self._functions:
            raise AttributeError(name)
        return lambda *values: self.call(name, *values)


def lower_functions(tree, dialect, stack=()):
    tree = tree.copy()
    for node in reversed(list(tree.walk())):
        if node.meta.get("selectjoin_json_get") and dialect == "postgres":
            # JSON_EXTRACT_PATH[_TEXT] accepts JSON, not JSONB/text. Normalize the
            # input explicitly instead of relying on the unknown column type.
            node.set("this", exp.Cast(this=node.this.copy(), to=exp.DataType.build("JSON")))
            node.meta.pop("selectjoin_json_get", None)
        if node.meta.get("selectjoin_round") and dialect == "postgres":
            node.set("this", exp.Cast(this=node.this.copy(), to=exp.DataType.build("DECIMAL")))
            node.meta.pop("selectjoin_round", None)
        if node.meta.get("selectjoin_split") and dialect == "postgres":
            replacement = exp.Anonymous(
                this="STRING_TO_ARRAY", expressions=[node.this.copy(), node.expression.copy()]
            )
            if node is tree:
                tree = replacement
            else:
                node.replace(replacement)
            continue
        if node.meta.get("selectjoin_regex_extract") and dialect == "postgres":
            value, pattern = node.this.copy(), node.expression.copy()
            match = exp.Anonymous(
                this="REGEXP_SUBSTR",
                expressions=[
                    value.copy(),
                    pattern.copy(),
                    exp.convert(1),
                    exp.convert(1),
                    exp.convert(""),
                    node.args["group"].copy(),
                ],
            )
            replacement = exp.Case(
                ifs=[
                    exp.If(
                        this=exp.Or(
                            this=exp.Is(this=value, expression=exp.Null()),
                            expression=exp.Is(this=pattern, expression=exp.Null()),
                        ),
                        true=exp.Null(),
                    )
                ],
                default=exp.Coalesce(this=match, expressions=[exp.convert("")]),
            )
            if node is tree:
                tree = replacement
            else:
                node.replace(replacement)
            continue
        spec = node.meta.get("selectjoin_function")
        if spec is None:
            continue
        identity = (spec.owner, spec.name)
        if identity in stack or len(stack) >= 32:
            raise SelectJoinError(f"Recursive SQL function expansion: {spec.name!r}.")
        builder = dict(spec.implementations).get(dialect, spec.builder)
        if builder is None:
            if spec.implementations:
                raise SelectJoinError(
                    f"Function {spec.name!r} has no implementation for {dialect!r}."
                )
            node.meta.pop("selectjoin_function", None)
            continue
        arguments = node.expressions
        value = builder(*[Expr(argument.copy()) for argument in arguments])
        if not isinstance(value, (Expr, exp.Expression)):
            raise SelectJoinError(f"Function {spec.name!r} must return a SQL expression.")
        replacement = expression(value)
        if (
            replacement.find(exp.Query)
            or replacement.find(exp.Table)
            or replacement.find(exp.Window)
        ):
            raise SelectJoinError(
                "Registered functions build scalar/aggregate expressions; "
                "use components for queries/windows."
            )
        available = {column.sql() for arg in arguments for column in arg.find_all(exp.Column)}
        if any(column.sql() not in available for column in replacement.find_all(exp.Column)):
            raise SelectJoinError(
                f"Function {spec.name!r} introduced columns outside its arguments."
            )
        if bool(replacement.find(exp.AggFunc)) != spec.aggregate:
            raise SelectJoinError(
                f"Function {spec.name!r} must match its declared aggregate behavior."
            )
        replacement = lower_functions(replacement, dialect, (*stack, identity))
        if node is tree:
            tree = replacement
        else:
            node.replace(replacement)
    return tree
