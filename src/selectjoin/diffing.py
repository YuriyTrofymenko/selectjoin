"""Compare a project's public shape with an earlier state and name what broke.

The shape of a model is what other things depend on: its table name, its columns
and their types, and its grain. Changing the query without changing the shape is
not a breaking change.
"""

import json
import subprocess
import tarfile
import tempfile
from pathlib import Path

from .api import SelectJoinError

VERSION = 1


def contract(project) -> dict:
    """The shape of every unit the project owns, as plain data."""
    project._ensure_validated()
    units = {}
    for name in sorted(project.units):
        if name in project.externals:
            continue
        unit = project.units[name]
        units[name] = {
            "kind": unit.kind,
            "relation": unit.relation or name,
            "materialization": unit.materialization,
            "grain": list(unit.grain),
            "columns": dict(unit.columns) if unit.columns is not None else None,
        }
    return {"version": VERSION, "dialect": project.dialect, "units": units}


def _git(args, cwd):
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=False)
    except FileNotFoundError as error:
        raise SelectJoinError("git is not installed; compare with a contract file.") from error


def _contract_at(root: Path, ref: str, load) -> dict:
    """Load the project as it was at a git ref, without touching the working tree."""
    if ref.startswith("-"):
        raise SelectJoinError(f"Invalid git ref: {ref!r}")
    top = _git(["rev-parse", "--show-toplevel"], root)
    if top.returncode:
        raise SelectJoinError(
            f"{root} is not in a git repository. Save a contract with "
            "'selectjoin contract --output FILE' and pass that file to --against."
        )
    top = Path(top.stdout.decode().strip()).resolve()
    prefix = root.resolve().relative_to(top).as_posix()
    with tempfile.TemporaryDirectory(prefix="selectjoin-diff-") as scratch:
        archive = Path(scratch) / "project.tar"
        result = _git(["archive", "--output", str(archive), ref, "--", prefix or "."], top)
        if result.returncode:
            reason = result.stderr.decode().strip().splitlines()[-1:] or ["unknown error"]
            raise SelectJoinError(f"Cannot read the project at git ref '{ref}': {reason[0]}")
        with tarfile.open(archive) as bundle:
            bundle.extractall(scratch, filter="data")
        try:
            return contract(load(Path(scratch) / prefix))
        except SelectJoinError as error:
            raise SelectJoinError(f"The project at '{ref}' does not compile: {error}") from error


def baseline(root: Path, against: str, load) -> dict:
    """Read a contract from a file, or build one from the project at a git ref."""
    path = Path(against)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise SelectJoinError(f"Cannot read contract {path}: {error}") from error
        if not isinstance(data, dict) or not isinstance(data.get("units"), dict):
            raise SelectJoinError(f"{path} is not a SelectJoin contract file.")
        return data
    return _contract_at(Path(root), against, load)


def compare(old: dict, new: dict) -> list[dict]:
    """List the differences between two contracts, breaking ones first."""
    changes = []

    def add(unit, breaking, change, detail, column=None):
        changes.append(
            {
                "unit": unit,
                "breaking": breaking,
                "change": change,
                "column": column,
                "detail": detail,
            }
        )

    before, after = old["units"], new["units"]
    for name in sorted(set(before) | set(after)):
        if name not in after:
            add(name, True, "unit_removed", f"{before[name]['kind']} removed")
            continue
        if name not in before:
            add(name, False, "unit_added", f"{after[name]['kind']} added")
            continue
        was, now = before[name], after[name]
        if was["relation"] != now["relation"]:
            add(name, True, "relation_changed", f"table {was['relation']} -> {now['relation']}")
        if was["grain"] != now["grain"]:
            shown = [", ".join(grain) or "none" for grain in (was["grain"], now["grain"])]
            add(name, True, "grain_changed", f"grain {shown[0]} -> {shown[1]}")
        if was["materialization"] != now["materialization"]:
            detail = f"materialization {was['materialization']} -> {now['materialization']}"
            add(name, False, "materialization_changed", detail)
        if was["columns"] is None or now["columns"] is None:
            if was["columns"] != now["columns"]:
                add(name, False, "columns_unknown", "columns cannot be compared; declare schemas")
            continue
        for column, data_type in was["columns"].items():
            if column not in now["columns"]:
                add(name, True, "column_removed", f"column removed: {column} ({data_type})", column)
            elif now["columns"][column] != data_type:
                detail = f"column type changed: {column} {data_type} -> {now['columns'][column]}"
                add(name, True, "column_type_changed", detail, column)
        for column, data_type in now["columns"].items():
            if column not in was["columns"]:
                add(name, False, "column_added", f"column added: {column} ({data_type})", column)
    return sorted(changes, key=lambda change: (not change["breaking"], change["unit"]))
