import json
import os
import signal
import sys
import time
from types import SimpleNamespace

import psutil
import pytest
from rich.console import Console

from community_ap_tools.generate import parallel, view
from community_ap_tools.generate.parallel import Status, new_batch, run_batch
from community_ap_tools.generate.stage import venv_python

# Stands in for Archipelago's Generate.py: uses CPU and memory in a child process, writes its
# pid where the test can find it, then succeeds with an output zip, fails, or hangs, by seed
CHILD = """
import sys, time
block = bytearray(60 * 1024 * 1024)
for i in range(0, len(block), 4096):
    block[i] = 1
end = time.monotonic() + float(sys.argv[1])
while time.monotonic() < end:
    sum(range(10000))
"""

FAKE_GENERATE = f"""
import argparse, os, subprocess, sys

parser = argparse.ArgumentParser()
parser.add_argument("--outputpath")
parser.add_argument("--seed", type=int)
args, _ = parser.parse_known_args()

child = subprocess.Popen([sys.executable, "-c", {CHILD!r}, "30" if args.seed == 99 else "1.5"])
with open(os.path.join(args.outputpath, "pids"), "w") as f:
    f.write(f"{{os.getpid()}} {{child.pid}}")
print(f"Generating with seed {{args.seed}}", flush=True)
child.wait()

if args.seed % 2:
    print("Something went wrong in a world", flush=True)
    sys.exit(1)
open(os.path.join(args.outputpath, f"AP_{{args.seed}}000.zip"), "w").close()
print("Done. Enjoy.", flush=True)
"""


@pytest.fixture
def fake_stage(tmp_path):
    stage = tmp_path / "stage"
    python = venv_python(stage)
    python.parent.mkdir(parents=True)
    os.symlink(sys.executable, python)
    (stage / "Generate.py").write_text(FAKE_GENERATE)
    # Generations run with Archipelago's file picker turned off, through its settings module
    (stage / "settings.py").write_text("no_gui = False\n")
    players = tmp_path / "Players"
    players.mkdir()
    return stage, players


def test_new_batch_gives_each_generation_a_seed_and_folder(tmp_path):
    batch = new_batch(tmp_path / "stage", tmp_path / "Players", tmp_path / "batches", 3, seed=40)
    assert [g.seed for g in batch.generations] == [40, 41, 42]
    assert len({g.folder for g in batch.generations}) == 3
    assert all(g.folder.parent == batch.folder for g in batch.generations)

    random = new_batch(tmp_path / "stage", tmp_path / "Players", tmp_path / "batches", 2, seed=None)
    assert [g.seed for g in random.generations] == [None, None]


def test_runs_started_together_get_their_own_folders(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from community_ap_tools.generate.pipeline import new_work_folder, tidy_work_folder
    with ThreadPoolExecutor(8) as pool:
        folders = list(pool.map(lambda _: new_work_folder(tmp_path / "generations"), range(8)))
    assert len(set(folders)) == 8 and all(f.is_dir() for f in folders)

    # A run that generated keeps its record and the apworlds it used, but not the room's others
    used, unused = folders[0], folders[1]
    for folder in (used, unused):
        for name in ("downloads/apworlds.zip", "apworlds/a.apworld", "Players/a.yaml", "archipelago/worlds/a.apworld"):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text("x")
    (used / "gen-1").mkdir()
    tidy_work_folder(used)
    tidy_work_folder(unused)
    assert sorted(str(p.relative_to(used)) for p in used.rglob("*") if p.is_file()) == [
        "Players/a.yaml", "archipelago/worlds/a.apworld"]
    # One that stopped before generating leaves nothing
    assert not unused.exists()


def test_batch_tracks_results_cpu_and_memory(fake_stage, tmp_path):
    stage, players = fake_stage
    updates = []
    batch = new_batch(stage, players, tmp_path / "batches", 3, seed=10)  # seeds 10, 11, 12

    run_batch(batch, lambda b: updates.append([g.status for g in b.generations]))

    assert [g.status for g in batch.generations] == [Status.SUCCEEDED, Status.FAILED, Status.SUCCEEDED]
    assert [Status.RUNNING] * 3 in updates
    first, failed, _ = batch.generations
    assert first.seed_name == "10000"
    assert first.output_zip == first.folder / "AP_10000.zip"
    assert failed.returncode == 1 and failed.output_zip is None
    assert "Something went wrong in a world" in failed.tail

    for g in batch.generations:
        # The 60 MB the child process holds count towards its generation
        assert g.usage.peak_rss > 60 * 1024 * 1024
        assert g.usage.cpu_seconds > 0.5
        assert g.usage.peak_cpu_percent > 30
        assert g.log_path.read_text().startswith(f"Generating with seed {g.seed}")

    assert batch.system.memory_total > 0
    record = json.loads((batch.folder / "generations.json").read_text())
    assert [r["status"] for r in record["generations"]] == ["succeeded", "failed", "succeeded"]
    assert record["generations"][0]["peak_rss_bytes"] == first.usage.peak_rss
    assert record["generations"][0]["seed_name"] == "10000"


def test_ctrl_c_stops_every_process(fake_stage, tmp_path):
    stage, players = fake_stage
    batch = new_batch(stage, players, tmp_path / "batches", 2, seed=98)  # 99 runs for 30 seconds

    def interrupt_once_started(b):
        if all((g.folder / "pids").exists() for g in b.generations) and b.generations[0].done:
            raise KeyboardInterrupt

    start = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run_batch(batch, interrupt_once_started)
    assert time.monotonic() - start < 20

    assert batch.generations[0].status == Status.SUCCEEDED
    hanging = batch.generations[1]
    assert hanging.status == Status.CANCELLED
    for pid in map(int, (hanging.folder / "pids").read_text().split()):
        assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    record = json.loads((batch.folder / "generations.json").read_text())
    assert [r["status"] for r in record["generations"]] == ["succeeded", "cancelled"]


def test_views_render(fake_stage, tmp_path):
    stage, players = fake_stage
    batch = new_batch(stage, players, tmp_path / "batches", 2, seed=20)
    run_batch(batch)

    console = Console(record=True, width=120)
    console.print(view.render(batch))
    console.print(view.summary_table(batch))
    text = console.export_text()
    assert "20000" in text and "Peak RAM" in text and "System" in text

    single = new_batch(stage, players, tmp_path / "batches", 1, seed=30)
    run_batch(single)
    console.print(view.render(single))
    assert "Done. Enjoy." in console.export_text()


@pytest.mark.parametrize("seconds,text", [(5, "0:05"), (65, "1:05"), (3725, "1:02:05")])
def test_duration(seconds, text):
    assert view.duration(seconds) == text


def test_failure_reason_skips_exit_noise_and_lists_invalid_files(tmp_path):
    from community_ap_tools.generate.parallel import Generation

    g = Generation(1, tmp_path, tmp_path, tmp_path / "gen-1", None)
    g.tail.extend([
        "Traceback (most recent call last):",
        '    raise ValueError(f"Encountered {len(player_errors)} error(s) in player files. "',
        "ValueError: Encountered 2 error(s) in player files. See logs for full tracebacks.",
        "",
        "1. File A.yaml document #1 (with name: A) is invalid. Please fix your yaml.",
        "Exception: No world found to handle game Minecraft.",
        "2. File B.yaml document #1 (with name: B) is invalid. Please fix your yaml.",
        " Which caused: Options.OptionError: Error generating option item_links in Timespinner",
        "Press enter to close.Exception ignored in atexit callback: <built-in function input>",
        "EOFError: EOF when reading a line",
    ])
    assert g.failure_reason() == [
        "ValueError: Encountered 2 error(s) in player files. See logs for full tracebacks.",
        "1. File A.yaml document #1 (with name: A) is invalid. Please fix your yaml.",
        "2. File B.yaml document #1 (with name: B) is invalid. Please fix your yaml.",
    ]

    other = Generation(2, tmp_path, tmp_path, tmp_path / "gen-2", None)
    other.tail.extend(["FileNotFoundError: Zelda no Densetsu.sfc", "Press enter to close.",
                       "EOFError: EOF when reading a line"])
    assert other.failure_reason() == ["FileNotFoundError: Zelda no Densetsu.sfc"]


def _run_generate(stage, *args, env=None):
    import subprocess
    from community_ap_tools.generate import run_generate
    return subprocess.run([sys.executable, run_generate.__file__, *args], cwd=stage, capture_output=True,
                          text=True, check=True, env={**os.environ, **(env or {})}).stdout


def test_generations_run_without_the_file_picker(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "settings.py").write_text("no_gui = False\n")
    (stage / "Generate.py").write_text(
        "import sys, settings\nprint('no_gui', settings.no_gui, sys.argv)\n"
    )
    assert _run_generate(stage, "--seed", "5").strip() == "no_gui True ['Generate.py', '--seed', '5']"


# Stand-ins for Archipelago's worlds and options, behaving as they do where it matters:
# - an option rejects a value outside its range
# - each table of options has its own type_hints, made once (Archipelago caches it per class)
# - every world shares one progression_balancing class, and worlds can share a table of options
# - Generate.py refuses to run once worlds was imported
FAKE_WORLDS = """
class Range:
    range_start = 0
    range_end = 1
    default = 0
    def __init__(self, value):
        if value < self.range_start:
            raise Exception(f"{value} is lower than minimum")
        if value > self.range_end:
            raise Exception(f"{value} is higher than maximum")
        self.value = value

class ProgressionBalancing(Range):
    range_start = 0
    range_end = 99
    default = 50

class NumberOfPieces(Range):
    range_start = 4
    range_end = 2000
    default = 1000

class OptionsMeta(type):
    @property
    def type_hints(cls):
        if "_type_hints" not in cls.__dict__:
            cls._type_hints = dict(cls.hints)
        return cls._type_hints

class JigsawOptions(metaclass=OptionsMeta):
    hints = {"number_of_pieces": NumberOfPieces, "progression_balancing": ProgressionBalancing}

class HadesOptions(metaclass=OptionsMeta):
    hints = {"progression_balancing": ProgressionBalancing}

class TwinOptions(metaclass=OptionsMeta):
    hints = {"progression_balancing": ProgressionBalancing}

class Jigsaw:
    options_dataclass = JigsawOptions

class Hades:
    options_dataclass = HadesOptions

class TwinA:
    options_dataclass = TwinOptions

class TwinB:
    options_dataclass = TwinOptions

class AutoWorldRegister:
    world_types = {"Jigsaw": Jigsaw, "Hades": Hades, "Twin A": TwinA, "Twin B": TwinB}
"""

LIMITED_GENERATE = """
import sys
assert "worlds" not in sys.modules, "Worlds system should not be loaded before logging init."
from worlds.AutoWorld import AutoWorldRegister, NumberOfPieces, ProgressionBalancing
worlds = AutoWorldRegister.world_types
def option(game, name):
    return worlds[game].options_dataclass.type_hints[name]
pieces = option("Jigsaw", "number_of_pieces")
print("range", pieces.range_start, pieces.range_end, "default", pieces.default)
print("still a", issubclass(pieces, NumberOfPieces), pieces.__name__)
for value in (2000, 50, 1):
    try:
        print("value", value, pieces(value).value)
    except Exception as e:
        print("value", value, "rejected:", e)
for game in ("Jigsaw", "Hades", "Twin A", "Twin B"):
    balancing = option(game, "progression_balancing")
    print("balancing", game, balancing.range_end, balancing(99).value)
print("originals", NumberOfPieces.range_end, ProgressionBalancing.range_end)
"""


def test_option_limits_narrow_options_and_lower_values_outside_them(tmp_path):
    from community_ap_tools.generate.run_generate import APPLIED_MARKER, LIMITS_ENV

    stage = tmp_path / "stage"
    (stage / "worlds").mkdir(parents=True)
    (stage / "worlds" / "__init__.py").write_text("")
    (stage / "worlds" / "AutoWorld.py").write_text(FAKE_WORLDS)
    (stage / "settings.py").write_text("no_gui = False\n")
    (stage / "Generate.py").write_text(LIMITED_GENERATE)
    limits = tmp_path / "limits.json"
    limits.write_text(json.dumps({
        "Jigsaw": {"number_of_pieces": {"min": 10, "max": 500}, "progression_balancing": {"min": 0, "max": 50}},
        "Twin A": {"progression_balancing": {"min": 0, "max": 20}},
        "Not Installed": {"x": {"min": 1, "max": 2}},
    }))

    lines = _run_generate(stage, env={LIMITS_ENV: str(limits)}).splitlines()

    assert "range 10 500 default 500" in lines
    assert "still a True NumberOfPieces" in lines
    assert "value 2000 500" in lines
    assert "value 50 50" in lines
    assert "value 1 10" in lines
    reported = [json.loads(line[len(APPLIED_MARKER):]) for line in lines if line.startswith(APPLIED_MARKER)]
    assert {"game": "Jigsaw", "option": "number_of_pieces", "value": 2000, "applied": 500} in reported
    assert {"game": "Jigsaw", "option": "number_of_pieces", "value": 1, "applied": 10} in reported
    # Only the limited game's options change, even where the class or table of options is shared
    assert "balancing Jigsaw 50 50" in lines
    assert "balancing Hades 99 99" in lines
    assert "balancing Twin A 20 20" in lines
    assert "balancing Twin B 99 99" in lines
    assert "originals 2000 99" in lines

    # Without limits, the worlds are as they were
    unlimited = _run_generate(stage, env={LIMITS_ENV: ""}).splitlines()
    assert "range 4 2000 default 1000" in unlimited
    assert "value 2000 2000" in unlimited
    assert "value 1 rejected: 1 is lower than minimum" in unlimited
    assert not any(line.startswith(APPLIED_MARKER) for line in unlimited)


def test_a_minimum_keeps_the_texts_archipelago_reads():
    from community_ap_tools.generate.run_generate import limited_option

    # Reads text the way Archipelago's Range does
    class Balancing:
        range_start = 0
        range_end = 99
        default = 50

        def __init__(self, value):
            self.value = value

        @classmethod
        def from_text(cls, text):
            text = text.lower()
            if text.startswith("random-range-"):
                return cls.custom_range(text)
            if cls.range_start == 0 and text in ("true", "false"):
                return cls(cls.default if text == "true" else 0)
            return cls(int(text))

        @classmethod
        def custom_range(cls, text):
            low, high = sorted(int(part) for part in text.split("-")[-2:])
            if low < cls.range_start or high > cls.range_end:
                raise Exception(f"{low}-{high} is outside allowed range")
            return cls((low, high))

    reported = []
    limited = limited_option(Balancing, "Game", "balancing", 60, 99, reported.append)

    assert limited.from_text("False").value == 60
    assert limited.from_text("true").value == 60
    assert limited.from_text("30").value == 60
    assert [change["value"] for change in reported] == [0, 50, 30]
    assert limited.from_text("random-range-0-80").value == (60, 80)
    assert limited.from_text("random-range-middle-0-30").value == (60, 60)
    assert limited.from_text("random-range-70-80").value == (70, 80)
    with pytest.raises(ValueError):
        limited.from_text("random-range-low-high")


def test_a_batch_lists_each_limited_value_once(tmp_path):
    batch = new_batch(tmp_path / "stage", tmp_path / "Players", tmp_path / "batches", 2, seed=1)
    change = {"game": "Jigsaw", "option": "number_of_pieces", "value": 1000, "applied": 500}
    for generation in batch.generations:
        generation.limited = [change, change]
    batch.generations[0].limited.append({**change, "value": 600})
    assert batch.limits_applied() == [
        "Jigsaw: number_of_pieces 1000 became 500 (in 2 YAMLs)",
        "Jigsaw: number_of_pieces 600 became 500",
    ]


def test_a_limited_value_is_recorded_and_logged_readably(tmp_path):
    from community_ap_tools.generate.parallel import Generation
    from community_ap_tools.generate.run_generate import APPLIED_MARKER

    generation = Generation(1, tmp_path, tmp_path, tmp_path / "gen-1", None)
    line = generation._limit_applied(json.dumps(
        {"game": "Jigsaw", "option": "number_of_pieces", "value": 1000, "applied": 500}))
    assert line == "Option limit: Jigsaw: number_of_pieces 1000 became 500\n"
    assert generation.limited[0]["applied"] == 500
    assert APPLIED_MARKER not in line


def _pids_gone(pids, timeout=5.0):
    import psutil
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not any(psutil.pid_exists(p) and psutil.Process(p).status() != psutil.STATUS_ZOMBIE for p in pids):
            return True
        time.sleep(0.1)
    return False


def test_one_generation_can_be_stopped_while_the_others_carry_on(fake_stage, tmp_path):
    from community_ap_tools.generate import view

    stage, players = fake_stage
    # Seed 98 succeeds after 1.5s; seed 99 runs for 30s and gets stopped
    batch = new_batch(stage, players, tmp_path / "batches", 2, seed=98)
    hanging = batch.generations[1]
    messages = []

    def on_update(b):
        if hanging.status == Status.RUNNING and hanging.elapsed > 0.5 and hanging.stop_requested is None:
            messages.append(view.stop_requested_generations(b, [2]))
            messages.append(view.stop_requested_generations(b, [2, 7]))

    started = time.monotonic()
    run_batch(batch, on_update)

    assert time.monotonic() - started < 10
    assert [g.status for g in batch.generations] == [Status.SUCCEEDED, Status.CANCELLED]
    assert messages == ["Stopping generation 2", "There's no running generation 7"]
    assert "Stopped by you" in hanging.tail
    pids = [int(p) for p in (hanging.folder / "pids").read_text().split()]
    assert _pids_gone(pids)
    record = json.loads((batch.folder / "generations.json").read_text())
    assert [g["status"] for g in record["generations"]] == ["succeeded", "cancelled"]


def test_a_generation_that_ignores_sigterm_is_killed(fake_stage, tmp_path, monkeypatch):
    import community_ap_tools.generate.parallel as parallel

    stage, players = fake_stage
    (stage / "Generate.py").write_text(
        "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('ignoring SIGTERM', flush=True)\ntime.sleep(60)\n"
    )
    monkeypatch.setattr(parallel, "STOP_GRACE", 0.5)
    batch = new_batch(stage, players, tmp_path / "batches", 1, seed=None)
    generation = batch.generations[0]

    def on_update(_):
        if "ignoring SIGTERM" in generation.tail and generation.stop_requested is None:
            generation.request_stop()

    started = time.monotonic()
    run_batch(batch, on_update)
    assert time.monotonic() - started < 10
    assert generation.status == Status.CANCELLED


@pytest.fixture
def like_windows(monkeypatch):
    """Leaves out what Python doesn't have on Windows."""
    def without(module, *names):
        return SimpleNamespace(**{k: v for k, v in vars(module).items() if k not in names})

    monkeypatch.setattr(parallel, "WINDOWS", True)
    monkeypatch.setattr(parallel, "signal", without(signal, "SIGKILL", "SIGHUP"))
    monkeypatch.setattr(parallel, "os", without(os, "killpg"))


def test_generations_finish_and_stop_on_windows(fake_stage, tmp_path, like_windows):
    stage, players = fake_stage
    batch = new_batch(stage, players, tmp_path / "batches", 2, seed=98)
    hanging = batch.generations[1]

    def on_update(_):
        if hanging.elapsed > 0.5 and (hanging.folder / "pids").exists():
            hanging.request_stop()

    started = time.monotonic()
    run_batch(batch, on_update)
    assert time.monotonic() - started < 10
    assert [g.status for g in batch.generations] == [Status.SUCCEEDED, Status.CANCELLED]
    assert _pids_gone([int(p) for p in (hanging.folder / "pids").read_text().split()])


def test_a_leftover_child_is_killed_on_windows(fake_stage, tmp_path, like_windows):
    stage, players = fake_stage
    (stage / "Generate.py").write_text(
        "import os, subprocess, sys, time\n"
        "out = sys.argv[sys.argv.index('--outputpath') + 1]\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "open(os.path.join(out, 'pids'), 'w').write(str(child.pid))\n"
        "open(os.path.join(out, 'AP_5000.zip'), 'w').close()\n"
        "time.sleep(1.5)\n"
    )
    batch = new_batch(stage, players, tmp_path / "batches", 1, seed=5)
    run_batch(batch)
    generation = batch.generations[0]
    assert generation.status == Status.SUCCEEDED
    assert _pids_gone([int((generation.folder / "pids").read_text())])


def test_stopping_a_waiting_generation_cancels_it(tmp_path):
    batch = new_batch(tmp_path / "stage", tmp_path / "Players", tmp_path / "batches", 1, seed=None)
    batch.generations[0].request_stop()
    assert batch.generations[0].status == Status.CANCELLED


def test_number_prompt():
    from community_ap_tools.keys import NumberPrompt

    prompt = NumberPrompt()
    prompt.feed("1x2")
    assert prompt.buffer == "12"
    prompt.feed("\x7f3\r")
    assert prompt.buffer == "" and prompt.submitted() == [13]
    assert prompt.submitted() == []
    prompt.feed("4\x1b[A\n\n56789\r")  # Esc (from an arrow key) clears; empty Enter does nothing
    assert prompt.submitted() == [5678]


def test_stop_footer():
    from community_ap_tools.generate.view import stop_footer

    assert "type its number" in stop_footer("", None).plain
    assert "Stop generation 3" in stop_footer("3", "ignored while typing").plain
    assert stop_footer("", "Stopping generation 2").plain.startswith(" Stopping generation 2")


# Ignores SIGTERM, as a stuck generation might, and starts a child that does too
STUBBORN_GENERATE = """
import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, "-c",
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"])
out = sys.argv[sys.argv.index("--outputpath") + 1]
with open(os.path.join(out, "pids"), "w") as f:
    f.write(f"{os.getpid()} {child.pid}")
print("ready", flush=True)
time.sleep(60)
"""

# Runs a batch of stubborn generations in its own process, so the test can send it signals
BATCH_SCRIPT = """
import os, sys, time
from pathlib import Path
from community_ap_tools.generate import parallel
from community_ap_tools.generate.parallel import new_batch, run_batch
parallel.STOP_GRACE = float(sys.argv[3])
batch = new_batch(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[2]).parent / "batches", 2, seed=None)
def ready(b):
    if all((g.folder / "pids").exists() for g in b.generations) and not getattr(ready, "said", False):
        ready.said = True
        print("READY " + " ".join(str(g.folder) for g in b.generations), flush=True)
try:
    run_batch(batch, ready)
except KeyboardInterrupt:
    print("INTERRUPTED " + " ".join(g.status.value for g in batch.generations), flush=True)
    sys.exit(130)
"""


def _run_stubborn_batch(fake_stage, tmp_path, grace, signals):
    import signal as sig
    import subprocess

    stage, players = fake_stage
    (stage / "Generate.py").write_text(STUBBORN_GENERATE)
    script = tmp_path / "batch.py"
    script.write_text(BATCH_SCRIPT)
    proc = subprocess.Popen([sys.executable, str(script), str(stage), str(players), str(grace)],
                            stdout=subprocess.PIPE, text=True)
    line = proc.stdout.readline()
    assert line.startswith("READY"), line
    folders = line.split()[1:]
    pids = [int(p) for folder in folders for p in open(os.path.join(folder, "pids")).read().split()]
    started = time.monotonic()
    for s, delay in signals:
        time.sleep(delay)
        proc.send_signal(getattr(sig, s))
    out, _ = proc.communicate(timeout=30)
    return proc.returncode, out, pids, time.monotonic() - started


def test_a_second_ctrl_c_while_stopping_kills_everything_now(fake_stage, tmp_path):
    returncode, out, pids, took = _run_stubborn_batch(fake_stage, tmp_path, grace=20,
                                                      signals=[("SIGINT", 0.2), ("SIGINT", 1.0)])
    assert returncode == 130
    assert "INTERRUPTED cancelled cancelled" in out
    assert took < 10  # didn't wait out the 20s grace
    assert _pids_gone(pids)


def test_sigterm_to_cap_stops_the_generations(fake_stage, tmp_path):
    returncode, out, pids, took = _run_stubborn_batch(fake_stage, tmp_path, grace=1,
                                                      signals=[("SIGTERM", 0.2)])
    assert returncode == 130
    assert "INTERRUPTED cancelled cancelled" in out
    assert _pids_gone(pids)


# Runs a batch in the live view, as `cap` does, for a test to press keys in its terminal
LIVE_SCRIPT = """
import sys
from pathlib import Path
from community_ap_tools.generate import view
from community_ap_tools.generate.parallel import new_batch, run_batch
view.LiveView.CONFIRM_SECONDS = float(sys.argv[3])
batch = new_batch(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[2]).parent / "batches", 1, seed=99)
try:
    with view.LiveView() as on_update:
        run_batch(batch, on_update)
except KeyboardInterrupt:
    print("INTERRUPTED " + batch.generations[0].status.value, flush=True)
    sys.exit(130)
"""


class _LiveBatch:
    """LIVE_SCRIPT in a terminal of its own, where Ctrl-C is the key and not just a signal."""

    def __init__(self, stage, players, tmp_path, confirm_seconds):
        import pty

        script = tmp_path / "live.py"
        script.write_text(LIVE_SCRIPT)
        self.output = ""
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.environ.update(TERM="xterm", COLUMNS="140", LINES="40")
            os.execv(sys.executable, [sys.executable, str(script), str(stage), str(players), str(confirm_seconds)])

    def press_ctrl_c(self):
        self.output = ""
        os.write(self.fd, b"\x03")

    def read_until(self, text, timeout=15.0):
        """Whether the terminal shows this text in time, or before the script ends."""
        import select

        end = time.monotonic() + timeout
        while text not in self.output and time.monotonic() < end:
            if select.select([self.fd], [], [], 0.1)[0]:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:  # The script ended
                    break
                if not data:
                    break
                self.output += data.decode("utf-8", "ignore")
        return text in self.output

    def close(self):
        import signal

        try:
            if "INTERRUPTED" not in self.output:  # Otherwise it's exiting by itself
                os.kill(self.pid, signal.SIGTERM)
                self.read_until("INTERRUPTED")
            return os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])
        finally:
            os.close(self.fd)


def test_quitting_the_live_view_takes_two_ctrl_cs(fake_stage, tmp_path):
    live = _LiveBatch(*fake_stage, tmp_path, confirm_seconds=10)
    try:
        assert live.read_until("Generating with seed 99"), live.output
        live.press_ctrl_c()
        assert live.read_until("Press Ctrl-C again"), live.output
        assert not live.read_until("INTERRUPTED", timeout=1.5)
        live.press_ctrl_c()
        assert live.read_until("INTERRUPTED cancelled"), live.output
    finally:
        assert live.close() == 130


def test_a_ctrl_c_long_after_the_first_asks_again(fake_stage, tmp_path):
    live = _LiveBatch(*fake_stage, tmp_path, confirm_seconds=1)
    try:
        assert live.read_until("Generating with seed 99"), live.output
        for _ in range(2):
            live.press_ctrl_c()
            assert live.read_until("Press Ctrl-C again"), live.output
            assert not live.read_until("INTERRUPTED", timeout=1.5)
    finally:
        assert live.close() == 130  # SIGTERM still stops it straight away


def test_a_leftover_child_doesnt_hold_up_the_batch(fake_stage, tmp_path):
    stage, players = fake_stage
    (stage / "Generate.py").write_text(
        "import os, subprocess, sys\n"
        "out = sys.argv[sys.argv.index('--outputpath') + 1]\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "open(os.path.join(out, 'pids'), 'w').write(str(child.pid))\n"
        "open(os.path.join(out, 'AP_5000.zip'), 'w').close()\n"
        "print('Done. Enjoy.', flush=True)\n"
    )
    batch = new_batch(stage, players, tmp_path / "batches", 1, seed=5)
    started = time.monotonic()
    run_batch(batch)
    assert time.monotonic() - started < 10
    generation = batch.generations[0]
    assert generation.status == Status.SUCCEEDED
    assert "Done. Enjoy." in generation.tail
    assert _pids_gone([int((generation.folder / "pids").read_text())])


def test_a_stop_after_it_finished_keeps_the_success(fake_stage, tmp_path):
    stage, players = fake_stage
    batch = new_batch(stage, players, tmp_path / "batches", 1, seed=20)
    generation = batch.generations[0]
    generation.start()
    generation._proc.wait(30)
    generation.request_stop()  # typed in the moment before the batch noticed it had finished
    generation.poll()
    assert generation.status == Status.SUCCEEDED
    assert generation.output_zip is not None


def test_number_prompt_ignores_function_and_arrow_keys():
    from community_ap_tools.keys import NumberPrompt

    prompt = NumberPrompt()
    prompt.feed("\x1b[15~\x1b[5~\x1bOP\x1b[A")  # F5, PageUp, F1, Up
    assert prompt.buffer == ""
    prompt.feed("2\x1b[15~")
    assert prompt.buffer == ""  # Esc (the start of F5) clears what was typed
    prompt.feed("\x1b3\r")  # a lone Esc, then a key
    assert prompt.submitted() == [3]


def test_generations_write_the_spoiler_asked_for(tmp_path):
    def spoiler_of(batch):
        command = batch.generations[0].command()
        return command[command.index("--spoiler") + 1]

    assert spoiler_of(new_batch(tmp_path, tmp_path, tmp_path / "a", 1, seed=None)) == "1"
    full = new_batch(tmp_path, tmp_path, tmp_path / "b", 2, seed=None, spoiler=3)
    assert spoiler_of(full) == "3"
    assert all(g.to_dict()["spoiler"] == 3 for g in full.generations)


def test_progression_balancing_can_be_skipped(tmp_path):
    usual = new_batch(tmp_path, tmp_path, tmp_path / "a", 1, seed=None).generations[0]
    assert "--skip_prog_balancing" not in usual.command()
    assert usual.to_dict()["progression_balancing"] is True

    skipped = new_batch(tmp_path, tmp_path, tmp_path / "b", 1, seed=None, progression_balancing=False).generations[0]
    assert "--skip_prog_balancing" in skipped.command()
    assert skipped.to_dict()["progression_balancing"] is False


TRIGGER_WORLDS = """
class Choice:
    name_lookup = {0: "obscure", 1: "ambiguous", 2: "clear"}
    default = 2

class OptionsMeta(type):
    @property
    def type_hints(cls):
        return {"hint_clarity": Choice}

class SohOptions(metaclass=OptionsMeta):
    pass

class Soh:
    options_dataclass = SohOptions

class AutoWorldRegister:
    world_types = {"Ship of Harkinian": Soh}
"""

# Rolls triggers the way Archipelago's Generate.py does: an option the YAML leaves out is rolled as
# None, which then fails the YAML
TRIGGER_GENERATE = """
import copy, sys
assert "worlds" not in sys.modules

def roll_triggers(weights, triggers, valid_keys):
    weights = copy.deepcopy(weights)
    for trigger in triggers:
        section = weights[trigger["option_category"]]
        result = section.get(trigger["option_name"])
        section[trigger["option_name"]] = result
        if result == trigger["option_result"]:
            section.update(trigger["options"][trigger["option_category"]])
    return weights

def roll_settings(weights):
    game = weights["Ship of Harkinian"]
    weights = roll_triggers(weights, game["triggers"], set())
    value = weights["Ship of Harkinian"]["hint_clarity"]
    if value is None:
        raise KeyError('Could not find option "none" for "HintClarity"')
    return value

def main():
    from worlds.AutoWorld import AutoWorldRegister
    trigger = {"option_category": "Ship of Harkinian", "option_name": "hint_clarity", "option_result": "clear",
               "options": {"Ship of Harkinian": {"hint_clarity": "ambiguous"}}}
    for name, section in [("left out", {}), ("clear", {"hint_clarity": "clear"}),
                          ("obscure", {"hint_clarity": "obscure"})]:
        yaml = {"name": name, "Ship of Harkinian": {**section, "triggers": [trigger]}}
        print(name, roll_settings(yaml), "kept" if yaml["Ship of Harkinian"] == {**section, "triggers": [trigger]}
              else "changed")

main()
"""


def test_triggers_use_the_default_for_an_option_a_yaml_leaves_out(tmp_path):
    stage = tmp_path / "stage"
    (stage / "worlds").mkdir(parents=True)
    (stage / "worlds" / "__init__.py").write_text("")
    (stage / "worlds" / "AutoWorld.py").write_text(TRIGGER_WORLDS)
    (stage / "settings.py").write_text("no_gui = False\n")
    (stage / "Generate.py").write_text(TRIGGER_GENERATE)

    lines = _run_generate(stage).splitlines()

    # Left out, the option is the default, clear, so the trigger makes it ambiguous
    assert "left out ambiguous kept" in lines
    assert "clear ambiguous kept" in lines
    assert "obscure obscure kept" in lines


def test_filling_trigger_defaults():
    from community_ap_tools.generate.run_generate import default_value, fill_trigger_defaults

    class Choice:
        name_lookup = {0: "off", 1: "on"}
        default = 1

    class Number:
        default = 3

    class Options:
        type_hints = {"choice": Choice, "number": Number}

    class World:
        options_dataclass = Options

    assert default_value(Choice) == "on"
    assert default_value(Number) == 3
    worlds = {"Game": World}
    weights = {"Game": {"number": 5}, "Other": {}}
    triggers = [
        {"option_category": "Game", "option_name": "choice"},
        {"option_category": "Game", "option_name": "number"},  # set already
        {"option_category": "Game", "option_name": "unknown"},
        {"option_category": "Other", "option_name": "choice"},  # no such world
        {"option_category": None, "option_name": "choice"},
        "not a trigger",
    ]
    assert fill_trigger_defaults(weights, triggers, worlds) == ["Game: choice"]
    assert weights == {"Game": {"number": 5, "choice": "on"}, "Other": {}}
    assert fill_trigger_defaults(weights, None, worlds) == []


def test_the_live_tables_columns_stay_put_as_values_grow(tmp_path):
    import time as time_module
    from rich.console import Console
    from community_ap_tools.generate import view
    from community_ap_tools.generate.parallel import Status

    def header(cpu, rss, seed_name, seconds):
        batch = new_batch(tmp_path, tmp_path, tmp_path / "out", 1, seed=None)
        g = batch.generations[0]
        g.status = Status.RUNNING
        g.started, g.ended = time_module.monotonic() - seconds, time_module.monotonic()
        g.usage.cpu_percent, g.usage.rss, g.usage.peak_rss = cpu, rss, rss
        g.seed_name = seed_name
        console = Console(width=140, record=True, color_system=None)
        console.print(view.live_table(batch))
        return console.export_text().splitlines()[0]

    small = header(cpu=9, rss=9_000_000, seed_name=None, seconds=6)
    large = header(cpu=101, rss=1_000_000_000, seed_name="32964188836589562827", seconds=600)
    assert small == large


def test_the_spinner_turns_between_samples(tmp_path, monkeypatch):
    """The table is built once per sample, but the spinner moves each time the same table is drawn."""
    from rich.console import Console
    from community_ap_tools.generate import view
    from community_ap_tools.generate.parallel import Status

    batch = new_batch(tmp_path, tmp_path, tmp_path / "out", 1, seed=None)
    batch.generations[0].status = Status.RUNNING
    table = view.live_table(batch)
    now = [100.0]
    monkeypatch.setattr(view.time, "monotonic", lambda: now[0])

    frames = []
    for _ in range(3):
        console = Console(width=140, record=True, color_system=None)
        console.print(table)
        frames.append(console.export_text().splitlines()[1].split("running")[0].split()[-1])
        now[0] += 1 / view._Running.FRAMES_PER_SECOND
    assert len(set(frames)) == 3


OPTIMIZED_GENERATE = """
import argparse, os
parser = argparse.ArgumentParser()
parser.add_argument("--outputpath")
args, _ = parser.parse_known_args()
print("debug", __debug__, flush=True)
print("Could not access required locations for accessibility check. Missing: [Chest (Alice)]", flush=True)
print("Location Accessibility requirements not fulfilled.", flush=True)
open(os.path.join(args.outputpath, "AP_123.zip"), "w").close()
"""


def test_generations_run_optimized_and_report_unreachable_locations(tmp_path, monkeypatch):
    from rich.console import Console
    from community_ap_tools import ui
    from community_ap_tools.generate import view

    stage = tmp_path / "stage"
    python = venv_python(stage)
    python.parent.mkdir(parents=True)
    os.symlink(sys.executable, python)
    (stage / "Generate.py").write_text(OPTIMIZED_GENERATE)
    (stage / "settings.py").write_text("no_gui = False\n")
    players = tmp_path / "Players"
    players.mkdir()

    batch = new_batch(stage, players, tmp_path / "batches", 1, seed=None)
    assert batch.generations[0].command()[1] == "-O"
    run_batch(batch)

    g = batch.generations[0]
    assert g.status == Status.SUCCEEDED
    assert "debug False" in g.log_path.read_text()  # Archipelago's __debug__ checks are off
    assert g.unreachable_locations
    assert g.to_dict()["unreachable_locations"] is True

    console = Console(width=200, record=True, color_system=None)
    monkeypatch.setattr(ui, "console", console)
    view.print_summary(batch)
    assert "Generation 1: some locations that players' accessibility settings require can't be reached" \
        in console.export_text()


# Archipelago's user folder, as Utils.py and worlds/__init__.py work it out
USER_PATH_UTILS = """
import os
def local_path(*path):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), *path)
def user_path(*path):
    if not hasattr(user_path, "cached_path"):
        user_path.cached_path = local_path()
    return os.path.join(user_path.cached_path, *path)
"""
USER_PATH_WORLDS = """
import os
from Utils import local_path, user_path
user_folder = user_path("worlds") if user_path() != local_path() else user_path("custom_worlds")
loaded = sorted(os.listdir(user_folder))
"""
USER_PATH_GENERATE = """
import argparse, os, Utils, worlds
parser = argparse.ArgumentParser()
parser.add_argument("--outputpath")
args, _ = parser.parse_known_args()
print("user folder", Utils.user_path(), flush=True)
print("loaded", ",".join(worlds.loaded), flush=True)
open(os.path.join(args.outputpath, "AP_1.zip"), "w").close()
"""


def test_each_run_has_its_own_archipelago_user_folder(tmp_path):
    stage = tmp_path / "stage"
    python = venv_python(stage)
    python.parent.mkdir(parents=True)
    os.symlink(sys.executable, python)
    (stage / "Generate.py").write_text(USER_PATH_GENERATE)
    (stage / "settings.py").write_text("no_gui = False\n")
    (stage / "Utils.py").write_text(USER_PATH_UTILS)
    (stage / "worlds" / "AutoWorld.py").parent.mkdir()
    (stage / "worlds" / "__init__.py").write_text(USER_PATH_WORLDS)
    (stage / "worlds" / "AutoWorld.py").write_text("class AutoWorldRegister:\n    world_types = {}\n")
    (stage / "custom_worlds").mkdir()
    (stage / "custom_worlds" / "in_the_stage.apworld").write_text("x")

    batches = []
    for name in ("one", "two"):
        run = tmp_path / name
        (run / "Players").mkdir(parents=True)
        (run / "archipelago" / "worlds").mkdir(parents=True)
        (run / "archipelago" / "worlds" / f"{name}.apworld").write_text("x")
        batches.append(new_batch(stage, run / "Players", run, 1, seed=None, user_dir=run / "archipelago",
                                 commit="abc123"))
    for batch in batches:
        run_batch(batch)

    for name, batch in zip(("one", "two"), batches):
        log = batch.generations[0].log_path.read_text()
        assert batch.generations[0].status == Status.SUCCEEDED, log
        assert f"user folder {tmp_path / name / 'archipelago'}\n" in log
        assert f"loaded {name}.apworld\n" in log  # Its own, not the other run's or the stage's
        record = json.loads((batch.folder / "generations.json").read_text())
        assert record["checkout"] == str(stage) and record["commit"] == "abc123"
