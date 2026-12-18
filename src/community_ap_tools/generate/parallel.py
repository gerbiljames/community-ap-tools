"""Running several generations of a room at once, and tracking each one's CPU and memory.

Each generation is its own Generate.py process with its own seed, output folder and log. While
they run, the CPU and memory of each one's whole process tree is sampled, so that the summary
can say how heavy the room is to generate.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterator

import psutil

from . import run_generate
from .stage import archipelago_env, venv_python

# Archipelago's default plando, and items: YAMLs in lobby rooms can plando items
PLANDO = "bosses,items,connections,texts"
# Archipelago's spoiler levels: 0 none, 1 basic, 2 with the playthrough, 3 with paths to the items too.
# Basic by default, as working out the playthrough adds time on big rooms.
DEFAULT_SPOILER = 1

SAMPLE_INTERVAL = 0.5
# How long to wait for the rest of a finished generation's output
READER_JOIN_TIMEOUT = 2.0
# How long a generation that was asked to stop gets to exit before it's killed
STOP_GRACE = 5.0

WINDOWS = sys.platform == "win32"

_SEED_FROM_ZIP = re.compile(r"^AP_(\d+)\.zip$")
# What Archipelago logs under -O when locations the players' accessibility settings require can't
# all be reached, but every game can still be beaten: the seed is written anyway
UNREACHABLE_WARNING = "Location Accessibility requirements not fulfilled."


class Status(str, Enum):
    WAITING = "waiting"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class Usage:
    """CPU and memory of one generation's process tree, sampled while it runs."""

    rss: int = 0
    peak_rss: int = 0
    cpu_percent: float = 0.0
    peak_cpu_percent: float = 0.0
    cpu_seconds: float = 0.0
    _cpu_percent_total: float = 0.0
    _samples: int = 0

    @property
    def avg_cpu_percent(self) -> float:
        return self._cpu_percent_total / self._samples if self._samples else 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "peak_rss_bytes": self.peak_rss,
            "avg_cpu_percent": round(self.avg_cpu_percent, 1),
            "peak_cpu_percent": round(self.peak_cpu_percent, 1),
            "cpu_seconds": round(self.cpu_seconds, 1),
        }


@dataclass
class SystemUsage:
    cpu_percent: float = 0.0
    memory_used: int = 0
    memory_total: int = 0
    cpu_count: int = field(default_factory=lambda: os.cpu_count() or 1)

    @property
    def memory_percent(self) -> float:
        return 100 * self.memory_used / self.memory_total if self.memory_total else 0.0


class Generation:
    """One Generate.py process."""

    def __init__(self, number: int, stage: Path, players_dir: Path, folder: Path, seed: int | None,
                 limits_path: Path | None = None, spoiler: int = DEFAULT_SPOILER,
                 progression_balancing: bool = True, user_dir: Path | None = None):
        self.number = number
        self.user_dir = user_dir
        """Archipelago's user folder for this run (see stage.archipelago_env)"""
        self.spoiler = spoiler
        self.progression_balancing = progression_balancing
        self.limits_path = limits_path
        self.limited: list[dict[str, Any]] = []
        """Values the option limits changed, each with its game, option, value and applied value"""
        self.stage = stage
        self.players_dir = players_dir
        self.folder = folder
        self.seed = seed
        self.log_path = folder / "generate.log"
        self.status = Status.WAITING
        self.returncode: int | None = None
        self.output_zip: Path | None = None
        self.seed_name: str | None = None
        self.unreachable_locations = False
        """Whether Archipelago wrote the seed with some required locations out of reach"""
        self.started: float | None = None
        self.ended: float | None = None
        self.usage = Usage()
        self.tail: deque[str] = deque(maxlen=30)
        self.stop_requested: float | None = None
        """When the user asked for this generation to stop, while it's still exiting"""
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        # One psutil.Process per pid, kept so that cpu_percent() measures since the last sample
        self._tracked: dict[int, psutil.Process] = {}
        # Each process's CPU time when last seen, so that time from finished children still counts
        self._cpu_by_pid: dict[int, float] = {}

    @property
    def elapsed(self) -> float:
        if self.started is None:
            return 0.0
        return (self.ended or time.monotonic()) - self.started

    @property
    def last_line(self) -> str:
        return self.tail[-1] if self.tail else ""

    @property
    def done(self) -> bool:
        return self.status in (Status.SUCCEEDED, Status.FAILED, Status.CANCELLED)

    @property
    def stopping(self) -> bool:
        return self.status == Status.RUNNING and self.stop_requested is not None

    def command(self) -> list[str]:
        cmd = [
            str(venv_python(self.stage)),
            # As release builds of Archipelago run: in rooms this size, a few locations being out of
            # reach is fine, and without -O that fails the whole generation. Archipelago still fails
            # it if a game can't be beaten
            "-O",
            str(Path(run_generate.__file__)),
            "--player_files_path", str(self.players_dir),
            "--meta_file_path", str(self.players_dir / "meta.yaml"),
            "--outputpath", str(self.folder),
            "--spoiler", str(self.spoiler),
            "--plando", PLANDO,
        ]
        if self.seed is not None:
            cmd += ["--seed", str(self.seed)]
        if not self.progression_balancing:
            cmd.append("--skip_prog_balancing")
        return cmd

    def start(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        env = archipelago_env(self.user_dir)
        env.pop(run_generate.LIMITS_ENV, None)
        if self.limits_path:
            env[run_generate.LIMITS_ENV] = str(self.limits_path)
        self._proc = subprocess.Popen(
            self.command(),
            cwd=self.stage,
            env=env,
            # No stdin: anything in Archipelago that asks a question fails instead of waiting forever
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            # Its own process group, so that stopping it stops anything it started too
            start_new_session=True,
            # The same for Windows, where Ctrl-C would otherwise reach the generations as well as cap
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        self.started = time.monotonic()
        self.status = Status.RUNNING
        self._reader = threading.Thread(target=self._read_output, daemon=True)
        self._reader.start()

    def _read_output(self) -> None:
        assert self._proc and self._proc.stdout
        with self.log_path.open("w", encoding="utf-8", errors="replace") as log:
            for line in self._proc.stdout:
                if line.startswith(run_generate.APPLIED_MARKER):
                    line = self._limit_applied(line[len(run_generate.APPLIED_MARKER):])
                log.write(line)
                log.flush()
                line = line.rstrip()
                if UNREACHABLE_WARNING in line:
                    self.unreachable_locations = True
                if line:
                    self.tail.append(line)

    def _limit_applied(self, data: str) -> str:
        """Records a value a world limit changed, and the line to log for it."""
        try:
            change = json.loads(data)
            self.limited.append(change)
            return (f"Option limit: {change['game']}: {change['option']} {change['value']} "
                    f"became {change['applied']}\n")
        except (ValueError, KeyError, TypeError):
            return f"Option limit: {data}"

    def sample(self) -> None:
        """Measures the CPU and memory of the process and everything it started."""
        if not self._proc or self.status != Status.RUNNING:
            return
        try:
            root = self._tracked.setdefault(self._proc.pid, psutil.Process(self._proc.pid))
            processes = [root, *root.children(recursive=True)]
        except psutil.Error:
            return

        rss = 0
        cpu_percent = 0.0
        for proc in processes:
            proc = self._tracked.setdefault(proc.pid, proc)
            try:
                with proc.oneshot():
                    rss += proc.memory_info().rss
                    cpu_percent += proc.cpu_percent(None)
                    times = proc.cpu_times()
                    self._cpu_by_pid[proc.pid] = times.user + times.system
            except psutil.Error:
                continue

        usage = self.usage
        usage.rss = rss
        usage.peak_rss = max(usage.peak_rss, rss)
        usage.cpu_percent = cpu_percent
        usage.peak_cpu_percent = max(usage.peak_cpu_percent, cpu_percent)
        usage.cpu_seconds = sum(self._cpu_by_pid.values())
        # The first cpu_percent() of a process is always 0, so it doesn't count towards the average
        if self.elapsed > SAMPLE_INTERVAL:
            usage._cpu_percent_total += cpu_percent
            usage._samples += 1

    def poll(self) -> None:
        """Updates the status once the process has finished and all its output was read."""
        if not self._proc or self.status != Status.RUNNING:
            return
        if self._proc.poll() is None:
            if self.stop_requested is not None and time.monotonic() - self.stop_requested > STOP_GRACE:
                self._end(force=True)
            return
        self._finish()

    def _finish(self) -> None:
        """Records how the process ended. It must have exited."""
        assert self._proc
        # Anything it started that's still running is stopped with it. Otherwise a leftover child
        # holding its output open would keep the reader, and so the whole batch, waiting
        self._end(force=True)
        if self._reader:
            self._reader.join(READER_JOIN_TIMEOUT)
        self.ended = time.monotonic()
        self.returncode = self._proc.returncode
        self.usage.rss = 0
        self.usage.cpu_percent = 0.0
        zips = sorted(self.folder.glob("AP_*.zip"), key=lambda p: p.stat().st_mtime)
        if self.returncode == 0 and zips:
            # Even if a stop was asked for: it had already finished
            self.status = Status.SUCCEEDED
            self.output_zip = zips[-1]
            match = _SEED_FROM_ZIP.match(self.output_zip.name)
            self.seed_name = match.group(1) if match else None
        elif self.stop_requested is not None:
            self.status = Status.CANCELLED
        else:
            self.status = Status.FAILED
            if self.returncode == 0:
                self.tail.append("Generate.py finished but wrote no output zip")

    def request_stop(self) -> None:
        """Asks the generation to stop without waiting for it: poll() sees it exit, and kills it
        if it takes longer than STOP_GRACE. The others in the batch keep going."""
        if self.status == Status.WAITING:
            self.status = Status.CANCELLED
            return
        if self.status != Status.RUNNING or self.stop_requested is not None:
            return
        self.stop_requested = time.monotonic()
        self.tail.append("Stopped by you")
        self._end()

    def _end(self, force: bool = False) -> None:
        """Asks the process and everything it started to exit, or kills them with `force`. Windows
        has no way to ask, so there they're always killed."""
        if not self._proc:
            return
        if WINDOWS:
            self._kill_tree()
            return
        try:
            os.killpg(self._proc.pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass

    def _kill_tree(self) -> None:
        """Kills the process and its children one by one, for Windows, which can't signal a group.
        Once the process has exited its children can't be looked up, so the sampled ones count too."""
        assert self._proc
        processes = dict(self._tracked)
        with contextlib.suppress(psutil.Error):
            root = processes.setdefault(self._proc.pid, psutil.Process(self._proc.pid))
            for child in root.children(recursive=True):
                processes.setdefault(child.pid, child)
        for proc in processes.values():
            with contextlib.suppress(psutil.Error):
                proc.kill()

    def stop(self, grace: float = STOP_GRACE) -> None:
        """Stops the process and everything it started, waiting until it has."""
        stop_all([self], grace)

    def failure_reason(self) -> list[str]:
        """The lines of the output that say why the generation failed, without Archipelago's exit noise."""
        lines = [_strip_exit_noise(line) for line in self.tail]
        lines = [line for line in lines if line.strip() and not _is_exit_noise(line)]
        # Generate.py lists every invalid player file after this line, so show those too
        for i, line in enumerate(lines):
            if re.match(r"^\w*Error: Encountered \d+ error\(s\) in player files", line.strip()):
                return [line, *[l for l in lines[i + 1:] if re.match(r"^\d+\. File ", l)]]
        return lines[-1:] or ["no output"]

    def to_dict(self) -> dict[str, object]:
        return {
            "number": self.number,
            "status": self.status.value,
            "seed": self.seed,
            "spoiler": self.spoiler,
            "progression_balancing": self.progression_balancing,
            "seed_name": self.seed_name,
            "returncode": self.returncode,
            "seconds": round(self.elapsed, 1),
            "output_zip": str(self.output_zip) if self.output_zip else None,
            "unreachable_locations": self.unreachable_locations,
            "log": str(self.log_path),
            "failure": self.failure_reason() if self.status == Status.FAILED else None,
            "option_limits_applied": self.limited,
            **self.usage.to_dict(),
        }


# What Archipelago prints when it exits after an error: it waits for Enter, which fails without stdin
_EXIT_NOISE = ("Exception ignored in atexit callback", "EOFError: EOF when reading a line")


def _strip_exit_noise(line: str) -> str:
    return line.replace("Press enter to close.", "")


def _is_exit_noise(line: str) -> bool:
    return line.strip().startswith(_EXIT_NOISE)


@dataclass
class Batch:
    """Generations of a room started together."""

    folder: Path
    generations: list[Generation]
    started_at: str
    system: SystemUsage = field(default_factory=SystemUsage)
    peak_system_memory: int = 0
    checkout: str | None = None
    """The Archipelago checkout the generations ran in"""
    commit: str | None = None
    """Its commit"""
    patches: list[dict[str, Any]] = field(default_factory=list)
    """The community's patches applied to the apworlds the generations load"""

    @property
    def succeeded(self) -> list[Generation]:
        return [g for g in self.generations if g.status == Status.SUCCEEDED]

    @property
    def running(self) -> list[Generation]:
        return [g for g in self.generations if g.status == Status.RUNNING]

    @property
    def done(self) -> bool:
        return all(g.done for g in self.generations)

    def limits_applied(self) -> list[str]:
        """Each value the option limits changed. YAMLs' own values are the same in every generation,
        so each change is listed once, with how many YAMLs it was in."""
        counts: dict[tuple[str, str, str, str], int] = {}
        for generation in self.generations:
            here: dict[tuple[str, str, str, str], int] = {}
            for change in generation.limited:
                key = tuple(str(change.get(k)) for k in ("game", "option", "value", "applied"))
                here[key] = here.get(key, 0) + 1  # type: ignore[index]
            for key, count in here.items():
                counts[key] = max(counts.get(key, 0), count)
        return [
            f"{game}: {option} {value} became {applied}" + (f" (in {count} YAMLs)" if count > 1 else "")
            for (game, option, value, applied), count in sorted(counts.items())
        ]

    def write_record(self) -> Path:
        path = self.folder / "generations.json"
        record = {
            "started_at": self.started_at,
            "checkout": self.checkout,
            "commit": self.commit,
            "patches_applied": self.patches,
            "cpu_count": self.system.cpu_count,
            "memory_total_bytes": self.system.memory_total,
            "peak_system_memory_used_bytes": self.peak_system_memory,
            "generations": [g.to_dict() for g in self.generations],
        }
        path.write_text(json.dumps(record, indent=2) + "\n")
        return path


def new_batch(stage: Path, players_dir: Path, folder: Path, count: int, seed: int | None,
              limits_path: Path | None = None, spoiler: int = DEFAULT_SPOILER,
              progression_balancing: bool = True, user_dir: Path | None = None,
              commit: str | None = None, patches: list[dict[str, Any]] | None = None) -> Batch:
    """Generations for one run, each in its own gen-N folder in the run's folder."""
    started = datetime.now()
    generations = [
        Generation(
            number=i + 1,
            stage=stage,
            players_dir=players_dir,
            folder=folder / f"gen-{i + 1}",
            seed=None if seed is None else seed + i,
            limits_path=limits_path,
            spoiler=spoiler,
            progression_balancing=progression_balancing,
            user_dir=user_dir,
        )
        for i in range(count)
    ]
    folder.mkdir(parents=True, exist_ok=True)
    return Batch(folder=folder, generations=generations, started_at=started.isoformat(timespec="seconds"),
                 checkout=str(stage), commit=commit, patches=patches or [])


def _sample_system(batch: Batch) -> None:
    memory = psutil.virtual_memory()
    batch.system.cpu_percent = psutil.cpu_percent(None)
    batch.system.memory_used = memory.total - memory.available
    batch.system.memory_total = memory.total
    batch.peak_system_memory = max(batch.peak_system_memory, batch.system.memory_used)


def run_batch(batch: Batch, on_update: Callable[[Batch], None] | None = None) -> Batch:
    """Runs every generation of the batch at once and samples them until all have finished.

    On Ctrl-C, stops them all before letting the KeyboardInterrupt through. The record of the
    batch is written in the batch's folder either way.
    """
    psutil.cpu_percent(None)  # The first call only starts the measurement
    try:
        # Being killed or losing the terminal stops the generations too: they run in their own
        # sessions, so nothing else would
        with _signals_interrupt():
            for generation in batch.generations:
                generation.start()
            while not batch.done:
                _sample_system(batch)
                for generation in batch.generations:
                    generation.sample()
                    generation.poll()
                if on_update:
                    on_update(batch)
                if not batch.done:
                    time.sleep(SAMPLE_INTERVAL)
    except BaseException:
        stop_all(batch.generations, on_tick=(lambda: on_update(batch)) if on_update else None)
        raise
    finally:
        batch.write_record()
    if on_update:
        on_update(batch)
    return batch


_STOP_SIGNALS = tuple(s for s in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)) if s)


@contextlib.contextmanager
def _signals_interrupt() -> Iterator[None]:
    """SIGTERM and SIGHUP raise KeyboardInterrupt, as Ctrl-C does, so that cleanup runs."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def interrupt(signum: int, _frame: object) -> None:
        raise KeyboardInterrupt(signal.Signals(signum).name)

    previous = {s: signal.signal(s, interrupt) for s in _STOP_SIGNALS if s != signal.SIGINT}
    try:
        yield
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


@contextlib.contextmanager
def _signals_hurry() -> Iterator[threading.Event]:
    """While stopping, another Ctrl-C (or SIGTERM, SIGHUP) means "kill them now", rather than
    interrupting the cleanup and leaving generations running."""
    hurry = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        yield hurry
        return
    previous = {s: signal.signal(s, lambda *_: hurry.set()) for s in _STOP_SIGNALS}
    try:
        yield hurry
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def stop_all(generations: list[Generation], grace: float = STOP_GRACE,
             on_tick: Callable[[], None] | None = None) -> None:
    """Stops these generations together and everything they started, waiting until they have.

    Each gets SIGTERM, then SIGKILL once `grace` has passed for all of them (or straight away on
    another Ctrl-C). On Windows they're killed at once. A generation that finished in the meantime keeps its result."""
    for generation in generations:
        if generation.status == Status.WAITING:
            generation.status = Status.CANCELLED
    running = [g for g in generations if g.status == Status.RUNNING and g._proc]
    if not running:
        return
    now = time.monotonic()
    with _signals_hurry() as hurry:
        for generation in running:
            if generation.stop_requested is None:
                generation.stop_requested = now
            generation._end()
        deadline = now + grace
        while not hurry.is_set() and time.monotonic() < deadline:
            if all(g._proc.poll() is not None for g in running if g._proc):
                break
            if on_tick:
                try:
                    on_tick()
                except KeyboardInterrupt:
                    hurry.set()
                except Exception:
                    pass  # Showing progress must never stop the cleanup
            time.sleep(0.1)
        for generation in running:
            generation._end(force=True)
        for generation in running:
            assert generation._proc
            try:
                generation._proc.wait(5)
            except subprocess.TimeoutExpired:
                continue  # Unkillable (stuck in the kernel): nothing more can be done
            generation._finish()


def ensure_host_yaml(stage: Path, user_dir: Path | None = None) -> None:
    """Creates host.yaml in the run's user folder, so that generations starting together don't all
    write it."""
    if ((user_dir or stage) / "host.yaml").exists():
        return
    # Archipelago's modules come first; run_generate, for use_user_dir, after them
    code = (f"import sys; sys.path.append({str(Path(run_generate.__file__).parent)!r}); "
            "from run_generate import use_user_dir; use_user_dir(); "
            "import settings; settings.get_settings()")
    subprocess.run(
        [str(venv_python(stage)), "-c", code],
        cwd=stage,
        env=archipelago_env(user_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
