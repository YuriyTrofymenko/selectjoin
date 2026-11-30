"""Terminal output: styled with Rich in a terminal, plain text everywhere else.

Plain output is the contract that pipes, CI logs, and coding agents read, so it is
kept exactly as it was. Styling is added only when a person is looking: when the
stream is a terminal and --plain was not given. JSON and SQL written for another
program are never styled.
"""

import os
import re
import sys
from functools import cache

PLAIN = False  # set by --plain

_SUGGESTION = re.compile(r"(Did you mean ')([^']+)('\?)")


def pretty(stream=None) -> bool:
    """Should output to this stream be styled?"""
    stream = stream or sys.stdout
    if PLAIN or os.environ.get("TERM") == "dumb":
        return False
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


@cache
def console(err: bool = False):
    from rich.console import Console

    return Console(stderr=err, highlight=False)


def line(plain: str, rich: str | None = None) -> None:
    """One line of output; `rich` is Rich markup shown instead in a terminal."""
    if rich is not None and pretty():
        console().print(rich)
    else:
        print(plain)


def success(plain: str, detail: str) -> None:
    """A result line. In a terminal: a green check mark, then the detail."""
    from rich.markup import escape

    line(plain, f"[bold green]✓[/] {escape(detail)}")


def note(text: str) -> None:
    """A secondary line, dimmed in a terminal."""
    from rich.markup import escape

    line(text, f"[dim]{escape(text)}[/]")


def table(headers, rows, plain_lines, *, styles=(), title=None) -> None:
    """A table in a terminal; the given plain lines otherwise."""
    if not pretty():
        for text in plain_lines:
            print(text)
        return
    from rich import box
    from rich.table import Table
    from rich.text import Text

    grid = Table(
        box=box.SIMPLE_HEAD, show_edge=False, pad_edge=False, title=title, title_justify="left"
    )
    for index, header in enumerate(headers):
        style = styles[index] if index < len(styles) else None
        grid.add_column(header, header_style="dim", style=style, overflow="fold")
    for row in rows:
        grid.add_row(*[cell if isinstance(cell, Text) else Text(str(cell)) for cell in row])
    console().print(grid)


def sql(text: str, name: str | None = None) -> None:
    """SQL for a person to read is highlighted; SQL for a pipe is written as it is."""
    if not pretty():
        if name:
            print(f"-- {name}")
        print(text, end="")
        return
    from rich.syntax import Syntax

    if name:
        console().print(f"[dim]-- {name}[/]")
    console().print(Syntax(text.rstrip("\n"), "sql", theme="ansi_dark", background_color="default"))


def markdown(text: str) -> None:
    if not pretty():
        print(text, end="")
        return
    from rich.markdown import Markdown

    console().print(Markdown(text))


def steps(plain_lines, title: str, commands) -> None:
    """What to run next, as a short list of commands."""
    if not pretty():
        for text in plain_lines:
            print(text)
        return
    from rich.markup import escape

    out = console()
    out.print(f"[bold green]✓[/] {escape(title)}")
    out.print("[dim]Next:[/]")
    for command in commands:
        out.print(f"  [cyan]{escape(command)}[/]")


def overview(plain: str, groups, summaries) -> None:
    """The command list for `selectjoin` and `selectjoin --help`."""
    if not pretty():
        print(plain, end="")
        return
    out = console()
    out.print("[bold]selectjoin[/] [dim]COMMAND \\[options][/]\n")
    out.print("Write SQL models in Python and compile them to SQL.")
    out.print("[dim]Everything runs locally; nothing connects to a database.[/]\n")
    for title, names in groups:
        out.print(f"[bold]{title}[/]")
        for name in names:
            out.print(f"  [cyan]{name:<16}[/]{summaries[name]}")
        out.print()
    out.print("[bold]Options[/]")
    out.print(
        "  [cyan]-h, --help      [/]Show this message. For one command: selectjoin COMMAND -h"
    )
    out.print("  [cyan]--version       [/]Show the installed version")
    out.print("  [cyan]--plain         [/]Never style output, even in a terminal")
    out.print("  [cyan]--debug         [/]Show Python tracebacks for errors")
    out.print("\n[dim]New here? Run:[/] [cyan]selectjoin init my_project[/]")


def _styled(problem):
    """One error as Rich text: where it is, what is wrong, and the suggestion."""
    from rich.text import Text

    message = str(problem)
    text = Text()
    if getattr(problem, "located", False):
        where, _, message = message.partition(": ")
        text.append(where, style="cyan")
        text.append("\n  ")
    body = Text(message)
    for match in _SUGGESTION.finditer(message):
        body.stylize("bold green", match.start(2), match.end(2))
    return text.append_text(body)


def error(problem) -> None:
    """An error on stderr. Plain: `Error: ...`. In a terminal: located and colored."""
    if not pretty(sys.stderr):
        print(f"Error: {problem}", file=sys.stderr)
        return
    from rich.text import Text

    out = console(err=True)
    problems = getattr(problem, "errors", None)
    if not problems:
        out.print(Text.assemble(("✗ ", "bold red"), _styled(problem)))
        return
    out.print(Text.assemble(("✗ ", "bold red"), (f"{len(problems)} problems found", "bold")))
    for index, item in enumerate(problems, 1):
        out.print(Text.assemble((f"\n{index}. ", "dim"), _styled(item)))
