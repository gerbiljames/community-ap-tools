"""Shared terminal output: step headers, status lines, panels, progress bars and a log tail."""

from __future__ import annotations

import time
from collections import deque
from contextlib import contextmanager
from typing import Callable, Generator

from rich.console import Console, Group
from rich.live import Live
from rich.markup import escape
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TransferSpeedColumn,
)
from rich.text import Text

console = Console(highlight=False)


def step(number: int, total: int, title: str) -> None:
    console.print()
    console.rule(f"[bold cyan]Step {number}/{total}[/] · [bold]{title}[/]", align="left", style="cyan")


# Messages are Rich markup: pass anything from outside the tool (names, paths, output) through `escape`.
# soft_wrap keeps long paths on one line, so they can be copied.
def ok(message: str) -> None:
    console.print(f"[green]✔[/] {message}", soft_wrap=True)


def info(message: str) -> None:
    console.print(f"[cyan]•[/] {message}", soft_wrap=True)


def warn(message: str) -> None:
    console.print(f"[yellow]![/] {message}", soft_wrap=True)


def fail(message: str) -> None:
    console.print(f"[red]✘[/] {message}", soft_wrap=True)


def output_line(line: str) -> None:
    """A line of a process's output, shown as it is."""
    console.print(Text("  " + line, style="dim"), soft_wrap=True)


def error_panel(title: str, message: str, tail: list[str] | None = None, hint: str | None = None) -> None:
    parts: list[object] = [Text(message)]
    if tail:
        parts.append(Text("\n" + "\n".join(tail[-15:]), style="dim"))
    if hint:
        parts.append(Text("\n" + hint, style="yellow"))
    console.print(Panel(Group(*parts), title=f"[bold red]{title}[/]", border_style="red", expand=False))


def download_progress() -> Progress:
    return Progress(
        TextColumn("  {task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        console=console,
        transient=False,
    )


def git_progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(),
        TextColumn("{task.percentage:>3.0f}%"),
        console=console,
        transient=True,
    )


@contextmanager
def spinner(message: str) -> Generator[Callable[[str], None]]:
    """A spinner with `message`; the yielded function shows the latest output line under it."""
    with console.status(f"[bold]{message}[/]") as status:
        def update(line: str) -> None:
            line = line.strip()
            if line:
                status.update(f"[bold]{message}[/]\n  [dim]{escape(line[: console.width - 4])}[/]")

        yield update


class LogTail:
    """A live panel with the newest lines of a running process's output, and the time taken."""

    def __init__(self, title: str, lines: int = 15):
        self.title = title
        self.lines: deque[str] = deque(maxlen=lines)
        self.start = time.monotonic()
        self._live = Live(self._render(), console=console, refresh_per_second=8, transient=True)

    def _render(self) -> Panel:
        elapsed = int(time.monotonic() - self.start)
        body = Text("\n".join(line[: console.width - 6] for line in self.lines) or "Starting…", style="dim")
        return Panel(
            body,
            title=f"[bold]{self.title}[/]",
            subtitle=f"{elapsed // 60}m {elapsed % 60:02d}s",
            border_style="cyan",
        )

    def add(self, line: str) -> None:
        self.lines.append(line)
        self._live.update(self._render())

    def __enter__(self) -> LogTail:
        self._live.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        self._live.__exit__(*exc)


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"
