"""Project scripts: one place for code that works with the whole project.

A script is a file in the project's ``scripts/`` folder that defines ``run(project, ...)``.
What it does is up to its author. SelectJoin loads and validates the project, turns the
function's other parameters into command-line options, and calls it::

    selectjoin scripts                      # list them
    selectjoin run data_dictionary --layer marts
"""

from __future__ import annotations

import argparse
import ast
import importlib
import inspect
import re
import traceback
import typing
from dataclasses import dataclass
from pathlib import Path

from .api import SelectJoinError, closest

FOLDER = "scripts"
CHECKS = "checks"
_PART = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

TEMPLATE = '''"""Describe what this script does in one line."""


def run(project, layer: str = "", limit: int = 20):
    """Parameters after `project` become options: --layer, --limit."""
    models = project.models(layer=layer or None)
    for model in models[:limit]:
        print(model.name, ", ".join(model.columns or ()))
'''


@dataclass(frozen=True)
class Parameter:
    name: str
    annotation: str
    default: str | None

    @property
    def flag(self) -> str:
        return "--" + self.name.replace("_", "-")

    @property
    def required(self) -> bool:
        return self.default is None


@dataclass(frozen=True)
class Script:
    name: str
    path: Path
    description: str
    parameters: tuple[Parameter, ...]
    runnable: bool
    checks: bool = False

    @property
    def summary(self) -> str:
        """The description shown in a listing."""
        if self.checks:
            return "Data checks, not a script. List them with: selectjoin checks"
        return self.description if self.runnable else "(no run function)"

    def usage(self) -> str:
        options = [
            f"{item.flag} {item.name.upper()}" if item.required else f"[{item.flag}]"
            for item in self.parameters
        ]
        return " ".join(["selectjoin run", self.name, *options])


def _files(root: Path) -> dict[str, Path]:
    folder = root / FOLDER
    if not folder.is_dir():
        return {}
    found = {}
    for file in sorted(folder.rglob("*.py")):
        parts = file.relative_to(folder).with_suffix("").parts
        if any(part.startswith("_") for part in parts):
            continue
        if not all(_PART.fullmatch(part) for part in parts):
            raise SelectJoinError.at(
                "Script files and folders need plain names: letters, digits, and '_'.",
                file=file.relative_to(root),
            )
        found[".".join(parts)] = file
    return found


def _describe(name: str, file: Path, root: Path) -> Script:
    """Read a script's description and parameters from its source, without running it."""
    shown = file.relative_to(root)
    try:
        tree = ast.parse(file.read_text(encoding="utf-8"))
    except SyntaxError as error:
        raise SelectJoinError.at(str(error.msg), file=shown, line=error.lineno) from error
    function = next(
        (
            node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "run"
        ),
        None,
    )
    text = ast.get_docstring(tree) or (function and ast.get_docstring(function)) or ""
    description = text.strip().splitlines()[0] if text.strip() else ""
    # scripts/checks.py holds the project's data checks. SelectJoin collects those through
    # its build(project) function; it is not something to run.
    checks = name == CHECKS and function is None and any(
        isinstance(node, ast.FunctionDef) and node.name == "build" for node in tree.body
    )
    parameters = []
    if function:
        positional = function.args.args[1:]
        defaults = [None] * (len(positional) - len(function.args.defaults)) + list(
            function.args.defaults
        )
        pairs = list(zip(positional, defaults)) + list(
            zip(function.args.kwonlyargs, function.args.kw_defaults)
        )
        for argument, default in pairs:
            parameters.append(
                Parameter(
                    argument.arg,
                    ast.unparse(argument.annotation) if argument.annotation else "",
                    ast.unparse(default) if default is not None else None,
                )
            )
    return Script(name, shown, description, tuple(parameters), function is not None, checks)


def scripts(root: Path) -> list[Script]:
    """Every script in the project, described without importing or running any of them."""
    root = Path(root)
    return [_describe(name, file, root) for name, file in _files(root).items()]


def create(root: Path, name: str, *, force: bool = False) -> Path:
    """Write a starting point for a new script and return its path."""
    parts = name.split(".")
    if not all(_PART.fullmatch(part) for part in parts):
        raise SelectJoinError("Script names use letters, digits, and '_', with '.' for folders.")
    path = Path(root) / FOLDER / Path(*parts).with_suffix(".py")
    if path.exists() and not force:
        raise SelectJoinError(f"Script already exists: {path}. Use --force to replace it.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE, encoding="utf-8")
    return path


_KINDS = {"str": str, "int": int, "float": float, "bool": bool, "Path": Path}


def _kind(annotation, default):
    """(value type, takes several values) for one parameter of a script's run function."""
    if isinstance(annotation, str):
        annotation = annotation.strip()
        several = re.fullmatch(r"(?:list|tuple|List|Tuple)\[(\w+)(?:, \.\.\.)?\]", annotation)
        if several:
            return _KINDS.get(several.group(1), str), True
        optional = re.fullmatch(r"(?:Optional\[(\w+)\]|(\w+) \| None|None \| (\w+))", annotation)
        if optional:
            annotation = next(group for group in optional.groups() if group)
        return _KINDS.get(annotation, str), False
    origin = typing.get_origin(annotation)
    if origin in (list, tuple):
        inner = [item for item in typing.get_args(annotation) if item is not Ellipsis]
        return (inner[0] if inner and inner[0] in _KINDS.values() else str), True
    if origin is not None:  # Optional[X] and X | None
        inner = [item for item in typing.get_args(annotation) if item is not type(None)]
        annotation = inner[0] if len(inner) == 1 else str
    if annotation in _KINDS.values():
        return annotation, False
    if annotation is inspect.Parameter.empty and default not in (inspect.Parameter.empty, None):
        if isinstance(default, (list, tuple)):
            return (type(default[0]) if default else str), True
        if type(default) in _KINDS.values():
            return type(default), False
    return str, False


def _options(script: Script, function, argv):
    """Turn command-line options into keyword arguments for the script's run function."""
    signature = inspect.signature(function)
    parameters = list(signature.parameters.values())
    if not parameters or parameters[0].kind not in (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        raise SelectJoinError.at(
            "run() must take the project as its first parameter: def run(project, ...).",
            file=script.path,
        )
    cli = argparse.ArgumentParser(
        prog=f"selectjoin run {script.name}",
        description=script.description or None,
        allow_abbrev=False,
    )
    for parameter in parameters[1:]:
        if parameter.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
            raise SelectJoinError.at(
                f"Parameter '{parameter.name}' cannot be positional-only: it is set by name.",
                file=script.path,
            )
        kind, several = _kind(parameter.annotation, parameter.default)
        required = parameter.default is inspect.Parameter.empty
        flag = "--" + parameter.name.replace("_", "-")
        if kind is bool and not several:
            cli.add_argument(
                flag,
                dest=parameter.name,
                action=argparse.BooleanOptionalAction,
                required=required,
                default=None if required else parameter.default,
            )
            continue
        cli.add_argument(
            flag,
            dest=parameter.name,
            type=kind,
            nargs="+" if several else None,
            required=required,
            default=None if required else parameter.default,
            metavar=parameter.name.upper(),
            help=None if required else f"default: {parameter.default!r}",
        )
    extra = any(item.kind is inspect.Parameter.VAR_KEYWORD for item in parameters)
    if not extra:
        return vars(cli.parse_args(argv))
    # A script that accepts **options receives any other --name value pairs as text.
    known, rest = cli.parse_known_args(argv)
    values = vars(known)
    index = 0
    while index < len(rest):
        item = rest[index]
        if not item.startswith("--") or len(item) < 3:
            raise SelectJoinError(f"Unexpected argument '{item}'. Options look like --name value.")
        key, _, inline = item[2:].partition("=")
        if inline or "=" in item:
            value, index = inline, index + 1
        elif index + 1 < len(rest) and not rest[index + 1].startswith("--"):
            value, index = rest[index + 1], index + 2
        else:
            value, index = True, index + 1
        values[key.replace("-", "_")] = value
    return values


def run(project, name: str, argv=()):
    """Run one script against a loaded project and return what its run function returns."""
    root = Path(project.root)
    files = _files(root)
    if name not in files:
        if not files:
            raise SelectJoinError(
                f"This project has no {FOLDER}/ folder yet. "
                "Create a script with: selectjoin scripts --new NAME"
            )
        suggestion = closest(name, files)
        hint = f" Did you mean '{suggestion}'?" if suggestion else ""
        error = SelectJoinError(f"Unknown script '{name}'.{hint} Run 'selectjoin scripts'.")
        error.suggestion = suggestion
        raise error
    script = _describe(name, files[name], root)
    if script.checks:
        raise SelectJoinError(
            f"{script.path} defines the project's data checks, which are compiled, not run. "
            "Use 'selectjoin checks' to list them or 'selectjoin compile-checks' for their SQL."
        )
    if not script.runnable:
        raise SelectJoinError.at(
            "Define a run(project) function for SelectJoin to call.", file=script.path
        )
    project._ensure_validated()
    module_parts = files[name].relative_to(root).with_suffix("").parts
    with project._imports():
        try:
            module = importlib.import_module(project._namespace + "." + ".".join(module_parts))
            function = module.run
            options = _options(script, function, list(argv))
            return function(project, **options)
        except (SelectJoinError, SystemExit, KeyboardInterrupt):
            raise
        except Exception as error:
            # Point at the line of the script that failed, not at SelectJoin's own frames.
            frames = [
                frame
                for frame in traceback.extract_tb(error.__traceback__)
                if Path(frame.filename) == files[name]
            ]
            line = frames[-1].lineno if frames else None
            raise SelectJoinError.at(
                f"{type(error).__name__}: {error}", file=script.path, line=line
            ) from error
