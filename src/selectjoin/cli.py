"""CLI for local project authoring, inspection, and SQL generation."""

import argparse
import json
import re
import sys
from pathlib import Path

from sqlglot import ErrorLevel, parse_one

from . import terminal as ui
from .api import SelectJoinError
from .project import Project
from .starter import init_project

# Commands in the order someone meets them, for `selectjoin --help`.
GROUPS = (
    ("Start", ("init", "new")),
    ("Check", ("check", "diff", "contract")),
    ("Compile and export", ("compile", "export", "compile-checks", "watch")),
    ("Explore", ("list", "layers", "inspect", "deps", "lineage", "serve", "checks")),
    ("Your scripts", ("scripts", "run")),
    ("Agents and editors", ("agents", "skills", "types")),
)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="selectjoin", description="Build SQL models in Python. Generate SQL locally."
    )
    summaries = {}

    def overview():
        lines = [
            "usage: selectjoin COMMAND [options]",
            "",
            "Write SQL models in Python and compile them to SQL.",
            "Everything runs locally; nothing connects to a database.",
            "",
        ]
        for title, names in GROUPS:
            lines.append(f"{title}:")
            lines += [f"  {name:<16}{summaries[name]}" for name in names]
            lines.append("")
        lines += [
            "Options:",
            "  -h, --help      Show this message. For one command: selectjoin COMMAND -h",
            "  --version       Show the installed version",
            "  --plain         Never style output, even in a terminal",
            "  --debug         Show Python tracebacks for errors",
            "",
            "New here? Run: selectjoin init my_project",
            "",
        ]
        return "\n".join(lines)

    cli.format_help = overview
    cli.print_help = lambda file=None: ui.overview(overview(), GROUPS, summaries)

    def fail(message):
        # argparse lists every command on one line; a suggestion is more useful.
        match = re.search(r"invalid choice: '([^']+)'", message)
        if match:
            from .api import closest

            suggestion = closest(match.group(1), subparsers.choices)
            hint = f" Did you mean '{suggestion}'?" if suggestion else ""
            message = (
                f"Unknown command '{match.group(1)}'.{hint} "
                "Run 'selectjoin --help' to see all commands."
            )
        ui.error(message)
        raise SystemExit(2)

    cli.error = fail
    cli.add_argument("--version", action="version", version="selectjoin 0.1.0")
    cli.add_argument("--debug", action="store_true", help="Show Python tracebacks for errors")
    cli.add_argument("--plain", action="store_true", help="Never style output")
    subparsers = cli.add_subparsers(dest="command")

    class commands:  # noqa: N801 - keeps the call sites below reading as before
        choices = subparsers.choices

        @staticmethod
        def add_parser(name, **options):
            summaries[name] = options.get("help", "")
            return subparsers.add_parser(name, description=options.get("help"), **options)

    init = commands.add_parser("init", help="Create a runnable example project")
    init.add_argument("path", nargs="?", default=".")
    init.add_argument(
        "--template",
        choices=("minimal", "layers", "shop", "incremental"),
        default="minimal",
        help="Starter to create (default: minimal)",
    )
    init.add_argument(
        "--bare",
        action="store_true",
        help="Minimal starter with one source and no model",
    )
    init.add_argument(
        "--include-staging",
        action="store_true",
        help="Include the staging model in the minimal starter (now the default)",
    )

    listing = commands.add_parser("list", help="List models and sources")
    listing.add_argument("--json", action="store_true")
    listing.add_argument("--layer", help="Show only models in this layer (or source)")
    layers = commands.add_parser("layers", help="List layers and how many models each has")
    layers.add_argument("--json", action="store_true")
    new = commands.add_parser("new", help="Create a model file for a layer")
    new.add_argument("name")
    new.add_argument("--layer", required=True)
    new.add_argument("--from", dest="upstream", required=True, help="Starting source or model")
    new.add_argument(
        "--grain", action="append", default=[], help="Row key; repeat for composite keys"
    )
    check = commands.add_parser("check", help="Validate the project and compile every unit")
    check.add_argument("--json", action="store_true", help="Print the result or error as JSON")
    export = commands.add_parser("export", help="Write the project in another tool's format")
    export.add_argument("format", choices=("dbt", "lookml", "airflow"))
    export.add_argument(
        "--output", type=Path, required=True, help="dbt project, Looker project, or dags folder"
    )
    export.add_argument("--layer", default="marts", help="lookml: layer to export (default: marts)")
    export.add_argument("--all", action="store_true", help="lookml: export every model")
    export.add_argument("--schema", help="lookml, airflow: schema the tables are built in")
    export.add_argument("--dag-id", default="selectjoin", help="airflow: DAG id")
    export.add_argument("--conn-id", default="warehouse", help="airflow: connection id")
    export.add_argument("--schedule", help="airflow: cron expression or preset (default: none)")
    export.add_argument("--dialect", help="Override the output SQL dialect")
    export.add_argument("--force", action="store_true", help="Replace previously exported files")
    export.add_argument(
        "--project", type=Path, help="Project directory (default: discover above cwd)"
    )
    diff = commands.add_parser(
        "diff", help="Report breaking changes since a git ref or a saved contract"
    )
    diff.add_argument("--against", required=True, help="Git ref (main, HEAD~1) or contract file")
    diff.add_argument("--json", action="store_true")
    contract = commands.add_parser("contract", help="Print the shape of every unit as JSON")
    contract.add_argument("--output", type=Path, help="Save to a file instead of printing")
    contract.add_argument("--force", action="store_true", help="Replace an existing file")
    skills = commands.add_parser("skills", help="List or install step-by-step agent skills")
    skills.add_argument("--write", action="store_true", help="Save them into the project")
    skills.add_argument(
        "--dir", type=Path, default=Path(".claude/skills"), help="Folder inside the project"
    )
    skills.add_argument("--force", action="store_true", help="Replace existing skill files")
    skills.add_argument("--json", action="store_true")
    skills.add_argument(
        "--project", type=Path, help="Project directory (default: discover above cwd)"
    )
    agents = commands.add_parser("agents", help="Print a guide for coding agents")
    agents.add_argument("--write", action="store_true", help="Save it as AGENTS.md in the project")
    agents.add_argument("--force", action="store_true", help="Replace an existing AGENTS.md")
    agents.add_argument(
        "--project", type=Path, help="Project directory (default: discover above cwd)"
    )

    compile_ = commands.add_parser("compile", help="Compile a model or source into SQL")
    compile_.add_argument("name", nargs="?")
    compile_.add_argument("--all", action="store_true", help="Compile all sources and models")
    compile_.add_argument("--layer", help="Compile every model in one layer")
    compile_.add_argument("--dialect", help="Override the output SQL dialect")
    compile_.add_argument("--output", type=Path, help="SQL file, or directory when using --all")
    compile_.add_argument("--force", action="store_true", help="Replace existing output SQL files")
    compile_.add_argument("--local", action="store_true", help="Show only this model's query")
    compile_.add_argument(
        "--readable",
        action="store_true",
        default=True,
        help="Use logical model names for CTEs (default)",
    )
    compile_.add_argument(
        "--materialize", action="store_true", help="Generate CREATE VIEW/TABLE SQL"
    )

    inspect_ = commands.add_parser("inspect", help="Show model columns, grain, and materialization")
    inspect_.add_argument("name")
    inspect_.add_argument("--json", action="store_true")
    lineage = commands.add_parser("lineage", help="Export model and column lineage as JSON")
    lineage.add_argument("name", nargs="?")
    lineage.add_argument("--column")
    lineage.add_argument("--depth", type=int, help="Show this many dependency hops")
    lineage.add_argument("--direction", choices=("both", "upstream", "downstream"), default="both")
    lineage.add_argument("--limit", type=int, default=100, help="Maximum nodes in a focused graph")
    serve = commands.add_parser("serve", help="Serve the local lineage explorer")
    serve.add_argument("--port", type=int, default=8765)
    watch = commands.add_parser("watch", help="Recompile a model after Python/config edits")
    watch.add_argument("name")
    watch.add_argument("--interval", type=float, default=0.5)
    watch.add_argument("--once", action="store_true", help="Compile once and exit")
    watch.add_argument("--output", type=Path)
    watch.add_argument("--force", action="store_true")
    types = commands.add_parser(
        "types", help="Generate typed model factories for editor completion"
    )
    types.add_argument("--output", type=Path, required=True)
    types.add_argument("--force", action="store_true")

    checks = commands.add_parser("checks", help="List data checks defined in checks.py")
    checks.add_argument("--layer", help="Show checks for models in this layer")
    checks.add_argument("--json", action="store_true")
    compile_checks = commands.add_parser(
        "compile-checks", help="Generate data check SQL; never run it"
    )
    compile_checks.add_argument("name", nargs="?")
    compile_checks.add_argument("--all", action="store_true")
    compile_checks.add_argument("--layer", help="Compile checks for models in this layer")
    compile_checks.add_argument("--dialect", help="Override the output SQL dialect")
    compile_checks.add_argument(
        "--output", type=Path, help="SQL file, or directory for --all/--layer"
    )
    compile_checks.add_argument("--force", action="store_true")

    scripts = commands.add_parser("scripts", help="List the project's scripts, or create one")
    scripts.add_argument("--new", metavar="NAME", help="Create scripts/NAME.py to start from")
    scripts.add_argument("--force", action="store_true", help="Replace an existing script")
    scripts.add_argument("--json", action="store_true")
    scripts.add_argument(
        "--project", type=Path, help="Project directory (default: discover above cwd)"
    )
    run_ = commands.add_parser(
        "run",
        help="Run a script from scripts/ against the project",
        usage="selectjoin run [--project DIR] NAME [script options]",
    )
    run_.add_argument("name", help="Script name, as listed by 'selectjoin scripts'")
    run_.add_argument(
        "options",
        nargs=argparse.REMAINDER,
        help="Options for the script; 'selectjoin run NAME --help' lists them",
    )

    deps = commands.add_parser("deps", help="List upstream and downstream dependencies")
    deps.add_argument("name")
    deps.add_argument("--upstream", action="store_true")
    deps.add_argument("--downstream", action="store_true")
    deps.add_argument("--direct", action="store_true", help="Only immediate neighbors")
    deps.add_argument("--json", action="store_true")
    for command in (
        listing,
        layers,
        new,
        commands.choices["check"],
        diff,
        contract,
        compile_,
        deps,
        run_,
        checks,
        compile_checks,
        inspect_,
        lineage,
        serve,
        watch,
        types,
    ):
        command.add_argument(
            "--project", type=Path, help="Project directory (default: discover above cwd)"
        )
        command.add_argument("--as-of", help="Anchor date windows to an ISO date/timestamp")
        command.add_argument(
            "--full-refresh",
            action="store_true",
            help="Compile full history; incremental materialization creates a table",
        )
    return cli


def discover() -> Path:
    cwd = Path.cwd()
    for directory in (cwd, *cwd.parents):
        if (directory / "selectjoin.toml").is_file():
            return directory
    return cwd


def _write_sql(outputs: dict[Path, str], *, force: bool):
    for path in outputs:
        if path.suffix != ".sql":
            raise SelectJoinError(f"Output files must end in .sql: {path}")
        if path.exists() and not force:
            raise SelectJoinError(f"Output already exists: {path}. Use --force to regenerate it.")
        if path.exists() and not path.is_file():
            raise SelectJoinError(f"Output is not a file: {path}")
    for path, sql in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sql, encoding="utf-8")
        print(f"Wrote {path}", file=sys.stderr)


def run(args):
    if args.command == "init":
        if args.bare and (args.include_staging or args.template != "minimal"):
            raise SelectJoinError("--bare applies to the minimal starter on its own.")
        # A first project should have something to compile, so the minimal starter
        # comes with a staging model unless --bare is given.
        staging = args.include_staging or (args.template == "minimal" and not args.bare)
        init_project(args.path, template=args.template, include_staging=staging)
        example = {
            "minimal": "stg_orders" if staging else "orders",
            "layers": "mart_customer_revenue",
            "shop": "customer_revenue",
            "incremental": "stg_events",
        }[args.template]
        commands = [*([f"cd {args.path}"] if args.path != "." else []), "selectjoin check"]
        commands.append(f"selectjoin compile {example}")
        title = f"Created project: {args.path}"
        ui.steps([title, "Next:", *[f"  {command}" for command in commands]], title, commands)
        return
    if args.command in ("compile", "compile-checks"):
        if sum(map(bool, (args.name, args.all, args.layer))) != 1:
            unit = "check" if args.command == "compile-checks" else "model/source"
            raise SelectJoinError(f"Choose one {unit} name, --all, or --layer.")
    root = args.project or discover()
    if args.command == "skills":
        from .agents import skills, write_skills

        if args.write:
            target = (Path(root) / args.dir).resolve()
            if args.dir.is_absolute() or not target.is_relative_to(Path(root).resolve()):
                raise SelectJoinError("--dir must be a folder inside the project.")
            written = write_skills(Path(root) / args.dir, force=args.force)
            for path in written:
                print(f"Wrote {path}")
            return
        rows = [{"name": skill.name, "description": skill.description} for skill in skills()]
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            ui.table(
                ("Skill", "When an agent uses it"),
                [(row["name"], row["description"]) for row in rows],
                [f"{row['name']}\n  {row['description']}" for row in rows],
                styles=("cyan",),
            )
        return
    if args.command == "agents":
        from .agents import GUIDE

        if not args.write:
            ui.markdown(GUIDE)
            return
        target = Path(root) / "AGENTS.md"
        if target.exists() and not args.force:
            raise SelectJoinError(f"{target} already exists. Use --force to replace it.")
        target.write_text(GUIDE, encoding="utf-8")
        print(f"Wrote {target}")
        return
    if args.command == "export" and args.format == "airflow":
        from .airflow_export import write_airflow

        written = write_airflow(
            Project.load(root, full_refresh=True),
            args.output,
            dag_id=args.dag_id,
            conn_id=args.conn_id,
            schedule=args.schedule,
            dialect=args.dialect,
            schema=args.schema,
            force=args.force,
        )
        for path in written:
            print(f"Wrote {path}", file=sys.stderr)
        summary = f"Exported an Airflow DAG with {len(written) - 1} tasks to {args.output}"
        ui.success(summary, summary)
        return
    if args.command == "export" and args.format == "lookml":
        from .lookml_export import write_lookml

        written = write_lookml(
            Project.load(root, full_refresh=True),
            args.output,
            layer=args.layer,
            everything=args.all,
            dialect=args.dialect,
            schema=args.schema,
            force=args.force,
        )
        for path in written:
            print(f"Wrote {path}", file=sys.stderr)
        summary = f"Exported {len(written)} LookML views to {args.output}"
        ui.success(summary, summary)
        return
    if args.command == "export":
        from .dbt_export import write_dbt

        # dbt decides at run time whether a model is incremental, so export full queries.
        written = write_dbt(
            Project.load(root, full_refresh=True),
            args.output,
            dialect=args.dialect,
            force=args.force,
        )
        for path in written:
            print(f"Wrote {path}", file=sys.stderr)
        summary = f"Exported {len(written)} files to {args.output}"
        ui.success(summary, summary)
        return
    if args.command == "watch":
        from .development import watch

        watch(
            root,
            args.name,
            interval=args.interval,
            once=args.once,
            output=args.output,
            force=args.force,
            as_of=args.as_of,
            full_refresh=args.full_refresh,
        )
        return
    if args.command == "scripts":
        from . import scripts as project_scripts

        if args.new:
            path = project_scripts.create(root, args.new, force=args.force)
            print(f"Wrote {path}")
            ui.note(f"Run it with: selectjoin run {args.new}")
            return
        found = project_scripts.scripts(root)
        if args.json:
            rows = [
                {
                    "name": script.name,
                    "file": str(script.path),
                    "description": script.description,
                    "usage": script.usage(),
                    "parameters": [
                        {
                            "name": item.name,
                            "option": item.flag,
                            "type": item.annotation or None,
                            "default": item.default,
                            "required": item.required,
                        }
                        for item in script.parameters
                    ],
                }
                for script in found
            ]
            print(json.dumps(rows, indent=2))
            return
        if not found:
            print("No scripts yet. Create one with: selectjoin scripts --new NAME")
            return
        options = {
            script.name: " ".join(item.flag for item in script.parameters) or "-"
            for script in found
        }
        plain = [f"{'SCRIPT':<28} {'OPTIONS':<28} DESCRIPTION"]
        plain += [
            f"{script.name:<28} {options[script.name]:<28} "
            f"{script.description if script.runnable else '(no run function)'}"
            for script in found
        ]
        ui.table(
            ("Script", "Options", "Description"),
            [
                (
                    script.name,
                    options[script.name],
                    script.description if script.runnable else "(no run function)",
                )
                for script in found
            ],
            plain,
            styles=("cyan", "dim"),
        )
        return
    project = Project.load(root, as_of=args.as_of, full_refresh=args.full_refresh)
    if args.command == "run":
        from . import scripts as project_scripts

        result = project_scripts.run(project, args.name, args.options)
        # A script may return an exit code; anything else counts as success.
        return result if isinstance(result, int) and not isinstance(result, bool) else 0
    if args.command == "contract":
        from .diffing import contract

        text = json.dumps(contract(project), indent=2) + "\n"
        if not args.output:
            print(text, end="")
            return
        if args.output.exists() and not args.force:
            raise SelectJoinError(f"{args.output} already exists. Use --force to replace it.")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}")
        return
    if args.command == "diff":
        from .diffing import baseline, compare, contract

        def load(path):
            return Project.load(path, as_of=args.as_of, full_refresh=args.full_refresh)

        changes = compare(baseline(project.root, args.against, load), contract(project))
        breaking = sum(change["breaking"] for change in changes)
        if args.json:
            result = {"against": args.against, "breaking": breaking, "changes": changes}
            print(json.dumps(result, indent=2))
        elif not changes:
            message = f"No changes to any unit's shape since {args.against}."
            ui.success(message, message)
        else:
            from rich.text import Text

            other = len(changes) - breaking
            summary = f"Since {args.against}: {breaking} breaking, {other} other."
            width = max(len(change["unit"]) for change in changes)
            plain = [summary]
            rows = []
            for change in changes:
                label = "BREAKING" if change["breaking"] else "ok"
                plain.append(f"{label:<9} {change['unit']:<{width}}  {change['detail']}")
                style = "bold red" if change["breaking"] else "green"
                rows.append((Text(label, style=style), change["unit"], change["detail"]))
            ui.table(("", "Model", "Change"), rows, plain, styles=(None, "cyan"), title=summary)
        return 1 if breaking else 0
    if args.command == "types":
        from .development import editor_types

        if args.output.suffix != ".py":
            raise SelectJoinError("Typed factories must be saved to a .py file.")
        if args.output.exists() and not args.force:
            raise SelectJoinError("Output already exists; use --force to regenerate it.")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(editor_types(project), encoding="utf-8")
        print(f"Generated typed factories: {args.output}")
        return
    if args.command == "serve":
        from .server import serve

        serve(project.root, port=args.port, as_of=args.as_of, full_refresh=args.full_refresh)
        return
    if args.command == "lineage":
        print(
            json.dumps(
                project.lineage(
                    args.name,
                    args.column,
                    depth=args.depth,
                    direction=args.direction,
                    limit=args.limit,
                ),
                indent=2,
            )
        )
        return
    if args.command == "inspect":
        info = project.inspect(args.name)
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            head = f"{info['name']} · {info['layer'] or info['kind']} · {info['materialization']}"
            facts = [
                ("File", info["path"]),
                ("Grain", ", ".join(info["grain"]) or "not declared"),
                ("Upstream", ", ".join(info["upstream"]) or "none"),
                ("Downstream", ", ".join(info["downstream"]) or "none"),
            ]
            ui.line(head, f"[bold]{info['name']}[/] [dim]· {head.split(' · ', 1)[1]}[/]")
            if info["description"]:
                ui.note(info["description"])
            for label, value in facts:
                ui.line(f"{label + ':':<11} {value}", f"[dim]{label + ':':<11}[/] {value}")
            ui.line("", "")
            columns, notes = info["columns"], info["column_descriptions"]
            if not columns:
                ui.note("Columns are unknown. Declare a schema on the source this model reads.")
            else:
                width = max(len("COLUMN"), *map(len, columns))
                types = max(len("TYPE"), *map(len, columns.values()))
                heading = f"{'COLUMN':<{width}}  {'TYPE':<{types}}"
                plain = [(heading + ("  DESCRIPTION" if notes else "")).rstrip()]
                for column, data_type in columns.items():
                    row = f"{column:<{width}}  {data_type:<{types}}"
                    plain.append((row + "  " + notes.get(column, "")).rstrip())
                headers = ("Column", "Type", *(("Description",) if notes else ()))
                rows = [
                    (column, data_type, *((notes.get(column, ""),) if notes else ()))
                    for column, data_type in columns.items()
                ]
                ui.table(headers, rows, plain, styles=("cyan", "dim"))
        return
    if args.command == "new":
        name, path = project.new_model(
            args.name, layer=args.layer, upstream=args.upstream, grain=args.grain
        )
        try:
            shown = path.relative_to(Path.cwd())
        except ValueError:
            shown = path
        title = f"Created {name}: {shown}"
        command = f"selectjoin compile {name}"
        ui.steps([title, f"Edit the file, then run: {command}"], title, [command])
        return
    if args.command == "layers":
        rows = [
            {
                "name": layer.name,
                "path": str(project.model_directory + "/" + layer.path),
                "prefix": layer.prefix,
                "description": layer.description,
                "models": len(project.in_layer(layer.name)),
            }
            for layer in project.layers.values()
        ]
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            plain = [f"{'LAYER':<12} {'PREFIX':<9} {'MODELS':<7} USE CASE"]
            plain += [
                f"{row['name']:<12} {row['prefix']:<9} {row['models']:<7} {row['description']}"
                for row in rows
            ]
            ui.table(
                ("Layer", "Prefix", "Models", "Use case"),
                [(row["name"], row["prefix"], row["models"], row["description"]) for row in rows],
                plain,
                styles=("cyan", "dim"),
            )
        return
    if args.command in ("checks", "compile-checks"):
        checks = project.checks(layer=args.layer)
        if args.command == "checks":
            rows = [
                {
                    "name": check.name,
                    "model": check.model,
                    "layer": project.unit(check.model).layer,
                    "description": check.description,
                }
                for check in checks
            ]
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                plain = [f"{'CHECK':<42} {'LAYER':<12} RULE"]
                plain += [
                    f"{row['name']:<42} {row['layer'] or '-':<12} {row['description']}"
                    for row in rows
                ]
                ui.table(
                    ("Check", "Layer", "Rule"),
                    [(row["name"], row["layer"] or "-", row["description"]) for row in rows],
                    plain,
                    styles=("cyan", "dim"),
                )
            return
        if args.name:
            checks = [check for check in checks if check.name == args.name]
        if not checks:
            raise SelectJoinError(
                "No matching checks. Define checks.py and run 'selectjoin checks'."
            )
        compiled = {
            check.name: project.compile_check(check, dialect=args.dialect) for check in checks
        }
        if args.output:
            outputs = {
                args.output.joinpath(*name.split(".")).with_suffix(".sql")
                if args.all or args.layer
                else args.output: sql
                for name, sql in compiled.items()
            }
            _write_sql(outputs, force=args.force)
        else:
            for name, sql in compiled.items():
                ui.sql(sql, name if args.all or args.layer else None)
        return
    if args.command == "list":
        names = project.in_layer(args.layer) if args.layer else project.order()
        rows = [
            {
                "name": name,
                "kind": project.units[name].kind,
                "dependencies": sorted(project.units[name].dependencies),
                "description": project.units[name].description,
                "layer": project.units[name].layer,
                "grain": list(project.units[name].grain),
            }
            for name in names
        ]
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            plain = [f"{'LAYER':<12} {'NAME':<32} {'GRAIN':<20} DIRECT UPSTREAM"]
            plain += [
                f"{row['layer'] or '-':<12} {row['name']:<32} "
                f"{', '.join(row['grain']) or '-':<20} {', '.join(row['dependencies']) or '-'}"
                for row in rows
            ]
            ui.table(
                ("Layer", "Name", "Grain", "Direct upstream"),
                [
                    (
                        row["layer"] or "-",
                        row["name"],
                        ", ".join(row["grain"]) or "-",
                        ", ".join(row["dependencies"]) or "-",
                    )
                    for row in rows
                ],
                plain,
                styles=("dim", "cyan"),
            )
    elif args.command == "check":
        for name in project.order():
            project.compile(name)
        checks = project.checks()
        for check in checks:
            project.compile_check(check)
        if args.json:
            result = {
                "ok": True,
                "dialect": project.dialect,
                "units": len(project.units),
                "checks": len(checks),
            }
            print(json.dumps(result, indent=2))
            return
        validated = f"{len(project.units)} sources/models validated ({project.dialect})."
        ui.success(f"OK: {validated}", validated)
        if checks:
            ui.note(f"{len(checks)} data check queries compiled; no queries executed.")
    elif args.command == "deps":
        directions = [
            direction
            for direction in ("upstream", "downstream")
            if getattr(args, direction) or not (args.upstream or args.downstream)
        ]
        result = {
            direction: project.related(args.name, direction, direct=args.direct)
            for direction in directions
        }
        if args.json:
            print(json.dumps({"name": args.name, **result}, indent=2))
        else:
            for direction, names in result.items():
                reach = "direct" if args.direct else "transitive"
                heading = f"{direction} of {args.name} ({reach}):"
                ui.line(heading, f"[bold]{direction}[/] of [cyan]{args.name}[/] [dim]({reach})[/]")
                for name in names:
                    kind = project.units[name].kind
                    ui.line(f"  {kind:<8} {name}", f"  [dim]{kind:<8}[/] {name}")
                if not names:
                    ui.note("  (none)")
    elif args.command == "compile":
        names = (
            project.in_layer(args.layer)
            if args.layer
            else (project.order() if args.all else [args.name])
        )
        if not names:
            raise SelectJoinError(f"No models in layer '{args.layer}'.")
        if args.local and args.materialize:
            raise SelectJoinError("Choose --local or --materialize.")
        if args.materialize and (args.all or args.layer):
            # Sources are existing tables and ephemeral models are only ever inlined,
            # so neither has an object to create.
            names = [
                name
                for name in names
                if project.units[name].kind == "model"
                and project.units[name].materialization != "ephemeral"
            ]
            if not names:
                raise SelectJoinError("No models to materialize: only sources or ephemeral models.")
        compiled = {
            name: project.materialize(name, dialect=args.dialect)
            if args.materialize
            else (
                parse_one(
                    project.inspect(name, include_expanded=False)["local_sql"], read=project.dialect
                ).sql(
                    dialect=args.dialect or project.dialect,
                    pretty=True,
                    unsupported_level=ErrorLevel.RAISE,
                )
                + "\n"
                if args.local
                else project.compile(name, dialect=args.dialect, readable=args.readable)
            )
            for name in names
        }
        if args.output:
            outputs = {
                args.output.joinpath(*name.split(".")).with_suffix(".sql")
                if args.all or args.layer
                else args.output: sql
                for name, sql in compiled.items()
            }
            _write_sql(outputs, force=args.force)
        else:
            for name, sql in compiled.items():
                ui.sql(sql, name if args.all or args.layer else None)


def main(argv=None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    ui.PLAIN = args.plain
    if args.command is None:
        # A bare `selectjoin` is a question, not a mistake.
        cli.print_help()
        return 0
    try:
        return run(args) or 0
    except (SelectJoinError, OSError) as error:
        if args.debug:
            raise
        if args.command == "check" and args.json:
            from .agents import diagnostic

            problems = getattr(error, "errors", [error])
            report = {
                "ok": False,
                "error": diagnostic(problems[0]),
                "errors": [diagnostic(problem) for problem in problems],
            }
            print(json.dumps(report, indent=2))
            return 1
        ui.error(error)
        return 1
    except KeyboardInterrupt:
        return 130
