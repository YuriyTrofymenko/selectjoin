"""Conditional expressions and explicit SQL window frames."""

from dataclasses import dataclass

from sqlglot import exp

from .api import SelectJoinError
from .relation import Expr, expression


class Case(Expr):
    def when(self, condition, value):
        if isinstance(condition, str):
            raise SelectJoinError("CASE conditions require expressions; use fn.raw() for SQL.")
        tree = self.tree.copy()
        tree.set(
            "ifs",
            [*tree.args.get("ifs", []), exp.If(this=expression(condition), true=expression(value))],
        )
        return Case(tree)

    def otherwise(self, value):
        tree = self.to_expression()
        tree.set("default", expression(value))
        return Expr(tree)

    def to_expression(self):
        if not self.tree.args.get("ifs"):
            raise SelectJoinError("case() requires at least one when(condition, value).")
        return self.tree.copy()


def case():
    return Case(exp.Case())


def if_else(condition, true, false):
    return case().when(condition, true).otherwise(false)


@dataclass(frozen=True)
class Frame:
    """Bounds are signed offsets; None is unbounded and zero is the current row."""

    kind: str
    start: int | None = None
    end: int | None = 0

    def __post_init__(self):
        if self.kind not in {"ROWS", "RANGE", "GROUPS"}:
            raise SelectJoinError("Window frame kind must be ROWS, RANGE, or GROUPS.")
        if any(value is not None and type(value) is not int for value in (self.start, self.end)):
            raise SelectJoinError("Frame bounds must be signed integers or None for unbounded.")
        if self.start is not None and self.end is not None and self.start > self.end:
            raise SelectJoinError("Window frame start must not exceed its end.")

    def to_expression(self):
        def bound(value, side):
            if value is None:
                return "UNBOUNDED", side
            if value == 0:
                return "CURRENT ROW", None
            return exp.convert(abs(value)), "PRECEDING" if value < 0 else "FOLLOWING"

        start, start_side = bound(self.start, "PRECEDING")
        end, end_side = bound(self.end, "FOLLOWING")
        return exp.WindowSpec(
            kind=self.kind, start=start, start_side=start_side, end=end, end_side=end_side
        )


def rows_between(start=None, end=0):
    return Frame("ROWS", start, end)


def range_between(start=None, end=0):
    return Frame("RANGE", start, end)


def groups_between(start=None, end=0):
    return Frame("GROUPS", start, end)
