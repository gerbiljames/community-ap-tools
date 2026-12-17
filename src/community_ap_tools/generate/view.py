"""Showing a batch of generations: live while they run, and a summary once they're done."""

from __future__ import annotations

import signal
import threading
import time
from types import TracebackType
from typing import Any, Callable

from rich.console import Group, RenderableType
from rich.live import Live
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .. import ui
from ..keys import KeyReader, NumberPrompt
from .parallel import Batch, Generation, Status

_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

_STATUS_STYLE = {
    Status.WAITING: ("·", "dim", "waiting"),
    Status.SUCCEEDED: ("✔", "green", "done"),
    Status.FAILED: ("✘", "red", "failed"),
    Status.CANCELLED: ("■", "yellow", "cancelled"),
}


def duration(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


class _Running:
    """The running status, with a spinner that picks its frame each time it's drawn.

    The table is only rebuilt each time the generations are sampled, but redrawn 8 times a second,
    so a frame picked when building it would only move with the samples, and jerkily."""

    FRAMES_PER_SECOND = 8  # The live view's redraws a second

    def __rich__(self) -> Text:
        frame = _SPINNER[int(time.monotonic() * self.FRAMES_PER_SECOND) % len(_SPINNER)]
        return Text(f"{frame} running", style="cyan")


def _status(generation: Generation) -> RenderableType:
    if generation.stopping:
        return Text("■ stopping", style="yellow")
    if generation.status == Status.RUNNING:
        return _Running()
    icon, style, label = _STATUS_STYLE[generation.status]
    return Text(f"{icon} {label}", style=style)


def _meter(percent: float, width: int = 12) -> Text:
    percent = max(0.0, min(percent, 100.0))
    filled = round(width * percent / 100)
    style = "green" if percent < 70 else "yellow" if percent < 90 else "red"
    return Text("█" * filled, style=style) + Text("░" * (width - filled), style="dim")


def _system_line(batch: Batch) -> Text:
    system = batch.system
    running = len(batch.running)
    finished = sum(1 for g in batch.generations if g.done)
    line = Text("System  CPU ")
    line += _meter(system.cpu_percent)
    line += Text(f" {system.cpu_percent:3.0f}%   RAM ")
    line += _meter(system.memory_percent)
    line += Text(f" {ui.format_size(system.memory_used):>{_SIZE_WIDTH}} / {ui.format_size(system.memory_total)}   ")
    line += Text(f"{running} running · {finished}/{len(batch.generations)} finished", style="dim")
    return line


def _seed(generation: Generation) -> str:
    if generation.seed_name:
        return generation.seed_name
    return str(generation.seed) if generation.seed is not None else "random"


# The widest a size usually gets: "1023.9 MB"
_SIZE_WIDTH = 9


def live_table(batch: Batch) -> Table:
    # CPU is per core, as in top: a generation using two cores fully shows 200%
    # The number columns have room for their usual widest values from the start, so that the table
    # doesn't shift as values grow from 9% to 100%, or a seed goes from "random" to its 20 digits
    table = Table(box=None, padding=(0, 1), header_style="bold", expand=True)
    table.add_column("#", justify="right", width=3)
    table.add_column("Seed", no_wrap=True, min_width=20, max_width=22)
    table.add_column("Status", no_wrap=True, width=12)
    table.add_column("Time", justify="right", no_wrap=True, min_width=5)
    table.add_column("CPU", justify="right", no_wrap=True, min_width=4)
    table.add_column("RAM", justify="right", no_wrap=True, min_width=_SIZE_WIDTH)
    table.add_column("Peak RAM", justify="right", no_wrap=True, min_width=_SIZE_WIDTH)
    table.add_column("Last output", no_wrap=True, overflow="ellipsis", ratio=1)
    for g in batch.generations:
        running = g.status == Status.RUNNING
        table.add_row(
            str(g.number),
            _seed(g),
            _status(g),
            duration(g.elapsed),
            f"{g.usage.cpu_percent:.0f}%" if running else "",
            ui.format_size(g.usage.rss) if running else "",
            ui.format_size(g.usage.peak_rss) if g.usage.peak_rss else "",
            Text(g.last_line, style="dim"),
        )
    return table


def render(batch: Batch, tail_lines: int = 12) -> RenderableType:
    parts: list[RenderableType] = [_system_line(batch), Text(""), live_table(batch)]
    if len(batch.generations) == 1:
        # With one generation there's room to show more of what it's doing
        g = batch.generations[0]
        lines = list(g.tail)[-tail_lines:]
        parts.append(Text(""))
        parts.append(Panel(Text("\n".join(lines) or "Starting…", style="dim"), title="Generate.py",
                           border_style="cyan"))
    return Panel(Group(*parts), title=f"[bold]Generating[/] · {duration(_batch_elapsed(batch))}",
                 border_style="cyan")


def _batch_elapsed(batch: Batch) -> float:
    return max((g.elapsed for g in batch.generations), default=0.0)


def stop_footer(prompt: str, message: str | None) -> Text:
    """The line under the live view for stopping one generation."""
    if prompt:
        line = Text("Stop generation ", style="bold yellow") + Text(prompt, style="bold") + Text("▌", style="blink")
        return line + Text("   Enter to stop it · Esc to cancel", style="dim")
    line = Text(" To stop one generation, type its number and press Enter · Ctrl-C twice stops them all", style="dim")
    if message:
        line = Text(f" {message}", style="yellow") + Text("   ·") + line
    return line


def confirm_footer() -> Text:
    """The line under the live view after a first Ctrl-C."""
    return Text(" Press Ctrl-C again to stop every generation and quit", style="bold yellow")


def stop_requested_generations(batch: Batch, numbers: list[int]) -> str | None:
    """Stops the generations with these numbers. Returns what to tell the user, if anything."""
    message = None
    for number in numbers:
        generation = next((g for g in batch.generations if g.number == number), None)
        if generation is None or generation.done:
            message = f"There's no running generation {number}"
        elif generation.stopping:
            message = f"Generation {number} is already stopping"
        else:
            generation.request_stop()
            message = f"Stopping generation {number}"
    return message


class LiveView:
    """Shows the batch live in a terminal, or prints changes as lines when there's no terminal.

    In a terminal, typing a generation's number and Enter stops just that generation, and stopping
    them all takes a second Ctrl-C, so that a stray one doesn't lose hours of generating. Without a
    terminal there's nobody to ask, so the first SIGINT stops them."""

    MESSAGE_SECONDS = 5.0
    CONFIRM_SECONDS = 5.0  # How long after a Ctrl-C another one counts as the second

    def __init__(self, print_every: float = 30.0):
        self._live: Live | None = None
        self._last_print = 0.0
        self._print_every = print_every
        self._last_status: dict[int, Status] = {}
        self._prompt = NumberPrompt()
        self._keys: KeyReader | None = None
        self._body: RenderableType = Text("Starting…", style="dim")
        self._message: tuple[str, float] | None = None
        self._interrupted: float | None = None
        """When Ctrl-C was pressed, until it's pressed again"""
        self._old_sigint: Any = None

    def __enter__(self) -> Callable[[Batch], None]:
        if ui.console.is_terminal:
            self._keys = KeyReader(self._prompt).__enter__()
            # Rendered on every refresh, so that what's typed shows straight away
            live = Live(console=ui.console, refresh_per_second=_Running.FRAMES_PER_SECOND, transient=True,
                        get_renderable=self._renderable)
            live.__enter__()
            self._live = live
            if threading.current_thread() is threading.main_thread():
                self._old_sigint = signal.signal(signal.SIGINT, self._on_sigint)
        return self.update

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 tb: TracebackType | None) -> None:
        try:
            if self._live:
                self._live.__exit__(exc_type, exc, tb)
        finally:
            if self._keys:
                self._keys.__exit__(exc_type, exc, tb)
            if self._old_sigint is not None:
                signal.signal(signal.SIGINT, self._old_sigint)
                self._old_sigint = None

    def _on_sigint(self, _signum: int, _frame: object) -> None:
        if self._confirming():
            self._interrupted = None
            raise KeyboardInterrupt
        # The next redraw shows confirm_footer(). Drawing it here could interrupt a redraw halfway
        self._interrupted = time.monotonic()

    def _confirming(self) -> bool:
        interrupted = self._interrupted
        return interrupted is not None and time.monotonic() - interrupted < self.CONFIRM_SECONDS

    def _renderable(self) -> RenderableType:
        if self._confirming():
            return Group(self._body, confirm_footer())
        if not (self._keys and self._keys.active):
            return self._body
        message = None
        if self._message and time.monotonic() - self._message[1] < self.MESSAGE_SECONDS:
            message = self._message[0]
        return Group(self._body, stop_footer(self._prompt.buffer, message))

    def update(self, batch: Batch) -> None:
        if self._live:
            message = stop_requested_generations(batch, self._prompt.submitted())
            if message:
                self._message = (message, time.monotonic())
            self._body = render(batch)
            self._live.refresh()
            return
        # No terminal (piped or in a script): a line when a generation finishes, and every so often
        now = time.monotonic()
        for g in batch.generations:
            if g.done and self._last_status.get(g.number) != g.status:
                ui.info(f"Generation {g.number}: {g.status.value} after {duration(g.elapsed)}")
            self._last_status[g.number] = g.status
        if batch.running and now - self._last_print >= self._print_every:
            self._last_print = now
            for g in batch.running:
                ui.info(f"Generation {g.number}: {duration(g.elapsed)}, CPU {g.usage.cpu_percent:.0f}%, "
                        f"RAM {ui.format_size(g.usage.rss)} | {escape(g.last_line[:80])}")


def summary_table(batch: Batch) -> Table:
    table = Table(header_style="bold", box=None, padding=(0, 1))
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Result", no_wrap=True)
    table.add_column("Seed name", no_wrap=True)
    table.add_column("Time", justify="right", no_wrap=True)
    table.add_column("Peak RAM", justify="right", no_wrap=True)
    table.add_column("Avg CPU", justify="right", no_wrap=True)
    table.add_column("Peak CPU", justify="right", no_wrap=True)
    table.add_column("CPU time", justify="right", no_wrap=True)
    for g in batch.generations:
        usage = g.usage
        icon, style, label = _STATUS_STYLE.get(g.status, ("?", "", g.status.value))
        table.add_row(
            str(g.number),
            Text(f"{icon} {label}", style=style),
            g.seed_name or "",
            duration(g.elapsed),
            ui.format_size(usage.peak_rss) if usage.peak_rss else "",
            f"{usage.avg_cpu_percent:.0f}%",
            f"{usage.peak_cpu_percent:.0f}%",
            duration(usage.cpu_seconds),
        )
    return table


def print_summary(batch: Batch) -> None:
    ui.console.print(summary_table(batch))
    ui.console.print(
        f"[dim]Machine: {batch.system.cpu_count} cores, peak RAM in use "
        f"{ui.format_size(batch.peak_system_memory)} of {ui.format_size(batch.system.memory_total)}. "
        f"CPU is per core, so 100% is one core fully used.[/]"
    )
    for g in batch.generations:
        if g.status == Status.SUCCEEDED and g.unreachable_locations:
            ui.warn(f"Generation {g.number}: some locations that players' accessibility settings require "
                    "can't be reached, but every game can be beaten. Which ones is in its log: "
                    "search for \"Could not access required locations\".")
        if g.status == Status.FAILED:
            first, *more = g.failure_reason()
            ui.fail(f"Generation {g.number} failed: {escape(first)}")
            for line in more:
                ui.output_line(line)
            ui.output_line(f"Log: {g.log_path}")
