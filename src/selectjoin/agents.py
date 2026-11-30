"""Guidance for coding agents working in a SelectJoin project."""

import re
from dataclasses import dataclass
from pathlib import Path

from .api import SelectJoinError

GUIDE = """\
# Working in this SelectJoin project

SelectJoin compiles Python model files into SQL. It never connects to a database
and never runs SQL, so no command below needs credentials. Every command does import
this project's Python files, so treat a project you did not write like any other code.

## The loop

1. `selectjoin list --json` lists every source and model with its layer, grain,
   and direct dependencies.
2. `selectjoin inspect <name> --json` returns one unit's columns and types, grain,
   materialization, upstream and downstream units, and its SQL.
3. Edit the Python files. `selectjoin new <name> --layer <layer> --from <upstream>`
   scaffolds a model in the right folder with the right prefix.
4. `selectjoin check --json` validates the whole project offline. Exit code 0 and
   `"ok": true` mean every unit compiles. On failure, `errors` lists every
   problem found, each with `file`, `line`, and `suggestion`. A model downstream
   of a broken one is only analyzed once the upstream model is fixed.
5. `selectjoin compile <name>` prints the final SQL so the change can be reviewed.

Repeat steps 3 and 4 until the check passes. Do not report a change as done
before it does.

## Machine-readable output

| Command | Output |
| --- | --- |
| `selectjoin list [--layer LAYER] --json` | Units with kind, layer, grain, dependencies |
| `selectjoin layers --json` | Layers with folder, prefix, and model count |
| `selectjoin scripts --json` | Project scripts with their options and descriptions |
| `selectjoin inspect NAME --json` | Columns, types, grain, neighbors, SQL |
| `selectjoin deps NAME [--upstream] [--downstream] [--direct] --json` | Dependency names |
| `selectjoin lineage [NAME] [--column COLUMN]` | Model and column lineage (always JSON) |
| `selectjoin checks [--layer LAYER] --json` | Data checks defined in `scripts/checks.py` |
| `selectjoin check --json` | Validation result or a located error |
| `selectjoin diff --against REF --json` | Shape changes since a git ref, breaking ones flagged |

Results go to stdout. Human-readable errors go to stderr as one `Error: ...` line.
Output is styled only in an interactive terminal; when piped or captured it is
plain text, and `--json` output is never styled. `selectjoin --plain COMMAND`
forces plain output.
Exit codes: 0 success, 1 project or usage error, 130 interrupted.

## Rules

- `sources/` declares physical tables. `models/` holds one model per file.
  `components/` holds shared Python. `selectjoin.toml` holds the dialect and layers.
- `scripts/` holds everything that works with the whole project.
  `scripts/checks.py` defines data checks through `build(project)`. Every other
  file there is a script with `run(project, ...)`, run with
  `selectjoin run NAME [--option value]`. A script can do anything Python can,
  so read it before running it. Put new project-wide code there, not in loose
  files.
- Reference upstream units by name through `ref` or `source`. Physical table
  names belong in `sources/` only.
- Before changing or removing a model's columns, run
  `selectjoin deps <name> --downstream --json` to see what depends on it, and
  `selectjoin lineage <name> --column <column>` to trace one column.
- Units named `<package>.<name>` come from `[packages.*]` in `selectjoin.toml`.
  They belong to another project, such as a dbt project: reference them, but do
  not try to change them here.
- Before finishing a change, run `selectjoin diff --against <base branch> --json`.
  Report any breaking change (removed column, changed type or grain) instead of
  hiding it.
- Step-by-step skills for common tasks ship with the package. Run
  `selectjoin skills --write` to add them to `.claude/skills/`.
- Never edit generated `.sql` files. Change the Python and compile again.
- `selectjoin check` validates definitions only. It does not test data, and
  nothing here can confirm how a query behaves in the warehouse.
"""

_LOCATION = re.compile(r"(?<![\w./-])([\w./-]+\.(?:py|toml|json))(?::(\d+))?")
_SUGGESTION = re.compile(r"Did you mean '([^']+)'\?")


def diagnostic(error) -> dict:
    """The fields an agent acts on: message, file, line, and suggestion.

    Uses the location the error carries; for an error without one, falls back to
    reading a file name and a 'Did you mean' hint out of the message.
    """
    message = str(error)
    if getattr(error, "located", False):
        return {
            "message": message,
            "file": error.file,
            "line": error.line,
            "suggestion": error.suggestion,
        }
    location = _LOCATION.search(message)
    suggestion = _SUGGESTION.search(message)
    return {
        "message": message,
        "file": location.group(1) if location else None,
        "line": int(location.group(2)) if location and location.group(2) else None,
        "suggestion": getattr(error, "suggestion", None)
        or (suggestion.group(1) if suggestion else None),
    }


@dataclass(frozen=True)
class Skill:
    """One packaged agent skill: a SKILL.md with a name and a when-to-use description."""

    name: str
    description: str
    text: str


def skills() -> list[Skill]:
    """The skills bundled with the package, in name order."""
    found = []
    for path in sorted((Path(__file__).parent / "skills").glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        header = text.split("---", 2)[1] if text.startswith("---") else ""
        fields = dict(line.split(":", 1) for line in header.strip().splitlines() if ":" in line)
        found.append(Skill(fields["name"].strip(), fields["description"].strip(), text))
    return found


def write_skills(directory: Path, *, force=False) -> list[Path]:
    """Write every skill as <directory>/<name>/SKILL.md, refusing to replace files by default."""
    targets = {Path(directory) / skill.name / "SKILL.md": skill.text for skill in skills()}
    existing = [path for path in targets if path.exists()]
    if existing and not force:
        raise SelectJoinError(
            f"{len(existing)} skill files already exist, for example {existing[0]}. "
            "Use --force to replace them."
        )
    for path, text in targets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return sorted(targets)
