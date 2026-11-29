"""Small script entry points for local SQL generation."""

import argparse
from pathlib import Path

from .api import SelectJoinError
from .project import Project


def build_project(script, *, output="target/sql", argv=None):
    """Load the project beside a script and generate SQL, without executing it.

    Call under ``if __name__ == '__main__'`` with ``__file__``. Output paths are
    relative to the project. ``--overwrite`` explicitly regenerates existing SQL;
    ``argv`` supports embedding this entry point without consuming process args.
    Returns the generated name -> SQL mapping.
    """
    parser = argparse.ArgumentParser(description="Generate this project's SQL locally.")
    parser.add_argument(
        "--overwrite", action="store_true", help="Replace previously generated SQL files"
    )
    args = parser.parse_args(argv)
    root = Path(script).resolve().parent
    try:
        project = Project.load(root)
        if not project.models():
            queries = {}
            for source in project.sources():
                print(f"No models yet. SQL for the declared {source.name} input:")
                queries[source.name] = project.compile(source.name, readable=True)
                print(queries[source.name], end="")
            return queries

        destination = root / output
        queries = project.compile_all(output=destination, overwrite=args.overwrite)
        for name in queries:
            path = destination.joinpath(*name.split(".")).with_suffix(".sql")
            print(f"Generated SQL: {path}")
        return queries
    except (SelectJoinError, OSError) as error:
        parser.exit(1, f"Error: {error}\n")
