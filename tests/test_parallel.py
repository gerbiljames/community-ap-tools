import json
import os
import sys
import time

import psutil
import pytest
from rich.console import Console

from community_ap_tools.generate import view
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
    assert random.folder != batch.folder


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


def test_generations_run_without_the_file_picker(tmp_path):
    from community_ap_tools.generate.parallel import GENERATE_WITHOUT_FILE_PICKER

    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "settings.py").write_text("no_gui = False\n")
    (stage / "Generate.py").write_text(
        "import sys, settings\nprint('no_gui', settings.no_gui, sys.argv)\n"
    )
    import subprocess, sys
    out = subprocess.run([sys.executable, "-c", GENERATE_WITHOUT_FILE_PICKER, "--seed", "5"],
                         cwd=stage, capture_output=True, text=True, check=True).stdout
    assert out.strip() == "no_gui True ['Generate.py', '--seed', '5']"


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
