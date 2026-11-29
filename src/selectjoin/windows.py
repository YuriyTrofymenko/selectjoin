"""Resolve configurable, half-open date windows without a database connection."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlglot import exp

from .api import SelectJoinError


@dataclass(frozen=True)
class Window:
    name: str
    start: datetime
    end: datetime
    timezone: str
    overlap_hours: float = 0
    timestamp_type: str = "TIMESTAMPTZ"

    def predicate(self, column):
        """Use a bare timestamp column for a partition-friendly [start, end) filter."""
        from .relation import Expr, expression

        node = exp.column(column, quoted=True) if isinstance(column, str) else expression(column)
        bounds = [
            exp.Cast(
                this=exp.Literal.string(
                    (
                        value.replace(tzinfo=None) if self.timestamp_type == "TIMESTAMP" else value
                    ).isoformat(sep=" ")
                ),
                to=exp.DataType.build(self.timestamp_type),
            )
            for value in (self.start, self.end)
        ]
        return Expr(
            exp.and_(
                exp.GTE(this=node.copy(), expression=bounds[0]),
                exp.LT(this=node.copy(), expression=bounds[1]),
            )
        )

    def describe(self):
        return {
            "name": self.name,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "timezone": self.timezone,
            "overlap_hours": self.overlap_hours,
            "timestamp_type": self.timestamp_type,
        }


def resolve_windows(config, *, as_of=None):
    settings = config.get("windows", {})
    if not isinstance(settings, dict):
        raise SelectJoinError("windows must be named TOML tables.")
    if isinstance(as_of, str):
        try:
            as_of = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        except ValueError as error:
            raise SelectJoinError("--as-of must be an ISO date or timestamp.") from error
    if as_of is not None and not isinstance(as_of, datetime):
        raise SelectJoinError("as_of must be an ISO date/timestamp or datetime.")
    anchor = as_of or datetime.now(timezone.utc)
    result = {}
    for name, values in settings.items():
        if not isinstance(values, dict):
            raise SelectJoinError(f"windows.{name} must be a TOML table.")
        unknown = set(values) - {
            "days",
            "overlap_hours",
            "timezone",
            "start",
            "end",
            "timestamp_type",
        }
        if unknown:
            raise SelectJoinError(f"Unknown settings in windows.{name}: {sorted(unknown)}")
        days, overlap = values.get("days", 1), values.get("overlap_hours", 0)
        if type(days) is not int or days < 1:
            raise SelectJoinError(f"windows.{name}.days must be a positive integer.")
        if type(overlap) not in (int, float) or not isfinite(overlap) or overlap < 0:
            raise SelectJoinError(f"windows.{name}.overlap_hours must be finite and non-negative.")
        zone_name = values.get("timezone", "UTC")
        timestamp_type = values.get("timestamp_type", "TIMESTAMPTZ")
        if not isinstance(timestamp_type, str) or timestamp_type not in {
            "TIMESTAMP",
            "TIMESTAMPTZ",
        }:
            raise SelectJoinError(
                f"windows.{name}.timestamp_type must be TIMESTAMP or TIMESTAMPTZ."
            )
        try:
            zone = ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError, TypeError, ValueError) as error:
            raise SelectJoinError(f"Invalid timezone for windows.{name}: {zone_name!r}") from error
        local_anchor = (
            anchor.replace(tzinfo=zone) if anchor.tzinfo is None else anchor.astimezone(zone)
        )
        end = datetime.combine(local_anchor.date(), time(), tzinfo=zone)
        # Complete calendar days use local midnight; overlap is elapsed hours (also across DST).
        try:
            start = datetime.combine(end.date() - timedelta(days=days), time(), tzinfo=zone)
            start = (start.astimezone(timezone.utc) - timedelta(hours=overlap)).astimezone(zone)
        except OverflowError as error:
            raise SelectJoinError(
                f"windows.{name} exceeds the supported datetime range."
            ) from error
        if ("start" in values) != ("end" in values):
            raise SelectJoinError(f"windows.{name} needs both start and end for an explicit range.")
        if "start" in values:
            overlap = 0  # Explicit bounds are exact and override relative days/overlap.
            try:
                start, end = [
                    datetime.fromisoformat(str(values[key]).replace("Z", "+00:00"))
                    for key in ("start", "end")
                ]
                start, end = [
                    value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)
                    for value in (start, end)
                ]
            except ValueError as error:
                raise SelectJoinError(f"Invalid explicit range in windows.{name}.") from error
        if start.astimezone(timezone.utc) >= end.astimezone(timezone.utc):
            raise SelectJoinError(f"windows.{name}.start must be before end.")
        result[name] = Window(name, start, end, zone_name, overlap, timestamp_type)
    return result
