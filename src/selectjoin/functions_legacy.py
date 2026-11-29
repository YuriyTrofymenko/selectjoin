"""Compatibility for the earlier helpers that parsed strings as SQL expressions."""

from .relation import Expr


class _LegacyFunctions:
    def __getattr__(self, name):
        if name not in {"sum", "avg", "min", "max", "count", "cast", "trim", "lower", "sum_if"}:
            raise AttributeError(name)

        def invoke(*args, dialect=None, **kwargs):
            from . import functions as fn

            values = [
                fn.raw(value, dialect=dialect)
                if isinstance(value, str) and not (name == "cast" and index == 1)
                else value
                for index, value in enumerate(args)
            ]
            if isinstance(kwargs.get("where"), str):
                kwargs["where"] = fn.raw(kwargs["where"], dialect=dialect)
            result = getattr(fn, name)(*values, dialect=dialect, **kwargs)
            assert isinstance(result, Expr)
            return result

        return invoke


legacy = _LegacyFunctions()
