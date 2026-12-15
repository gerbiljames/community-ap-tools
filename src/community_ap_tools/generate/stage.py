"""Keeping a checkout of Archipelago, with a Python env, ready to generate with.

The stage belongs to the tool: every update resets it to the branch on the remote, so anything
edited in it by hand is lost.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

# Archipelago 0.6.8 runs on 3.11 to 3.13, see its ModuleUpdate.py
PYTHON_VERSION = "3.12"

_ENV_STAMP = ".cap-env.json"

LineCallback = Callable[[str], None]
ProgressCallback = Callable[[str, float | None], None]
"""Called with what git is doing and how far it is, from 0 to 100, when it says."""


class StageError(Exception):
    pass


class StageBusy(StageError):
    """Another `cap` is using the stage."""


def _lock_paths(stage: Path) -> tuple[Path, Path]:
    # Beside the stage rather than in it, so that it exists before the first clone
    return stage.with_name(stage.name + ".lock"), stage.with_name(stage.name + ".lock.json")


def _try_lock(fd: int) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _busy_message(info_path: Path) -> str:
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
        since = time.strftime("%H:%M", time.localtime(float(info["since"])))
        holder = f"{info['doing']} (process {info['pid']}, since {since})"
    except (OSError, ValueError, KeyError, TypeError):
        holder = "something"
    return (f"Another cap is using Archipelago's stage: {holder}. Changing the stage now would "
            "break it, so wait for it to finish, or stop it, then run again.")


@contextlib.contextmanager
def stage_lock(stage: Path, doing: str) -> Iterator[None]:
    """Holds the stage for this `cap` while it changes it or generates with it: one run swapping
    the apworlds or the checkout breaks another run's generations, which read their apworlds
    until the end. Raises StageBusy at once if another `cap` holds it.

    The operating system lets go of the lock when the process ends, however it ends, so a crashed
    run never leaves the stage locked."""
    lock_path, info_path = _lock_paths(stage)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if not _try_lock(fd):
            raise StageBusy(_busy_message(info_path))
        info_path.write_text(json.dumps({"pid": os.getpid(), "doing": doing, "since": time.time()}) + "\n",
                             encoding="utf-8")
        yield
    finally:
        os.close(fd)  # Also lets go of the lock


def stage_busy(stage: Path) -> str | None:
    """Why the stage can't be used now, or None if it's free. Only a check: it isn't held after."""
    try:
        with stage_lock(stage, "checking"):
            return None
    except StageBusy as e:
        return str(e)


@dataclass
class Tool:
    name: str
    found: bool
    detail: str


def check_tools() -> list[Tool]:
    tools = []
    for name, hint in (
        ("git", "Install git with your package manager."),
        ("uv", "Install uv: https://docs.astral.sh/uv/getting-started/installation/"),
    ):
        path = shutil.which(name)
        tools.append(Tool(name, path is not None, path or hint))
    return tools


@dataclass
class StageInfo:
    path: Path
    branch: str
    commit: str
    subject: str

    @property
    def python(self) -> Path:
        return venv_python(self.path)


def venv_python(stage: Path) -> Path:
    if sys.platform == "win32":
        return stage / ".venv" / "Scripts" / "python.exe"
    return stage / ".venv" / "bin" / "python"


def _read_chunks(stream) -> Iterator[str]:
    """Lines of a process's output, also split on the carriage returns git uses for progress."""
    buffer = b""
    while chunk := stream.read1(4096):
        buffer += chunk
        *lines, buffer = re.split(rb"[\r\n]", buffer)
        for line in lines:
            if line.strip():
                yield line.decode(errors="replace").rstrip()
    if buffer.strip():
        yield buffer.decode(errors="replace").rstrip()


def run(cmd: list[str], cwd: Path | None = None, on_line: LineCallback | None = None) -> list[str]:
    """Runs `cmd`, passing each output line to `on_line`. Raises StageError with the output if it fails."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "PYTHONUNBUFFERED": "1"}
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
    except FileNotFoundError as e:
        raise StageError(f"{cmd[0]} isn't installed") from e

    output: list[str] = []
    assert proc.stdout is not None
    try:
        for line in _read_chunks(proc.stdout):
            output.append(line)
            if on_line:
                on_line(line)
    finally:
        returncode = proc.wait()
    if returncode != 0:
        tail = "\n".join(output[-20:])
        raise StageError(f"`{' '.join(cmd)}` failed with exit code {returncode}:\n{tail}")
    return output


_GIT_PROGRESS = re.compile(r"^(?:remote: )?([A-Za-z ]+):\s+(\d+)%")


def _git_progress(progress: ProgressCallback | None) -> LineCallback | None:
    if not progress:
        return None

    def on_line(line: str) -> None:
        match = _GIT_PROGRESS.match(line)
        if match:
            progress(match.group(1).strip(), float(match.group(2)))
        else:
            progress(line, None)

    return on_line


def git(*args: str, cwd: Path, on_line: LineCallback | None = None) -> str:
    return "\n".join(run(["git", *args], cwd=cwd, on_line=on_line)).strip()


def update_checkout(
    stage: Path, repo_url: str, branch: str, progress: ProgressCallback | None = None
) -> StageInfo:
    """Clones the branch into `stage`, or resets an existing clone to the branch's newest commit."""
    on_line = _git_progress(progress)
    if not (stage / ".git").exists():
        if stage.exists() and any(stage.iterdir()):
            raise StageError(f"{stage} isn't empty and isn't a git checkout, so it can't be used as the stage.")
        stage.parent.mkdir(parents=True, exist_ok=True)
        run(
            ["git", "clone", "--progress", "--branch", branch, "--single-branch", repo_url, str(stage)],
            on_line=on_line,
        )
    else:
        git("remote", "set-url", "origin", repo_url, cwd=stage)
        git("fetch", "--progress", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", cwd=stage, on_line=on_line)
        git("checkout", "--force", "-B", branch, f"origin/{branch}", cwd=stage)
        git("reset", "--hard", f"origin/{branch}", cwd=stage)

    commit = git("rev-parse", "HEAD", cwd=stage)
    subject = git("log", "-1", "--format=%s", cwd=stage)
    return StageInfo(path=stage, branch=branch, commit=commit, subject=subject)


_GITHUB_REPO = re.compile(r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                          r"(?P<name>[^/]+/[^/]+?)(?:\.git)?/?$")


def repo_name(repo_url: str) -> str:
    """The repository as people know it: owner/name on GitHub, otherwise its URL."""
    match = _GITHUB_REPO.match(repo_url.strip())
    if match:
        return match.group("name")
    url = repo_url.strip().removesuffix("/")
    return url.removesuffix(".git")


def describe_branch(branch: str, repo_url: str) -> str:
    """The branch with its repository, so it's clear which Archipelago generates: for example
    "community-ap from gerbiljames/Archipelago-Crystal"."""
    return f"{branch} from {repo_name(repo_url)}"


def list_branches(repo_url: str) -> list[str]:
    """The branches of the repository, without cloning it."""
    output = run(["git", "ls-remote", "--heads", repo_url])
    prefix = "refs/heads/"
    branches = [line.split("\t", 1)[1][len(prefix):] for line in output if "\t" + prefix in line]
    return sorted(branches, key=str.lower)


def default_branch(repo_url: str) -> str | None:
    """The branch the repository names as its default (its HEAD), without cloning it."""
    for line in run(["git", "ls-remote", "--symref", repo_url, "HEAD"]):
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            return line[len("ref: refs/heads/"):-len("\tHEAD")]
    return None


def same_repo(a: str, b: str) -> bool:
    return repo_name(a) == repo_name(b)


def current_repo(stage: Path) -> str | None:
    """The repository the stage was last updated from, or None if there's no stage yet."""
    if not (stage / ".git").exists():
        return None
    try:
        return git("remote", "get-url", "origin", cwd=stage)
    except StageError:
        return None


def current_branch(stage: Path) -> str | None:
    """The branch the stage is on, or None if there's no stage yet."""
    if not (stage / ".git").exists():
        return None
    try:
        return git("rev-parse", "--abbrev-ref", "HEAD", cwd=stage)
    except StageError:
        return None


def _requirements_hash(stage: Path) -> str:
    digest = hashlib.sha256()
    files = [stage / "requirements.txt", *sorted(stage.glob("worlds/*/requirements.txt"))]
    for path in files:
        if path.is_file():
            digest.update(str(path.relative_to(stage)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


# Fails, naming the requirement, when one isn't installed: ModuleUpdate asks to install it through
# confirm(), which here stops instead
_CHECK_REQUIREMENTS = (
    "import sys, ModuleUpdate\n"
    "def missing(message):\n"
    "    print(message.strip(), flush=True)\n"
    "    sys.exit(3)\n"
    "ModuleUpdate.confirm = missing\n"
    "ModuleUpdate.update(yes=False)\n"
)


def env_is_current(stage: Path) -> bool:
    try:
        stamp = json.loads((stage / _ENV_STAMP).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    return venv_python(stage).exists() and stamp.get("requirements") == _requirements_hash(stage)


def ensure_env(stage: Path, on_line: LineCallback | None = None, force: bool = False) -> bool:
    """Creates the stage's Python env and installs Archipelago's requirements into it.

    Skips the install when the requirements haven't changed since the last one. Returns whether
    it installed anything.
    """
    if not force and env_is_current(stage):
        return False

    if not venv_python(stage).exists():
        # --seed: Archipelago's ModuleUpdate installs requirements with pip. --clear: a .venv left
        # without a working Python (say its Python was uninstalled) is replaced, not refused
        run(["uv", "venv", "--clear", "--seed", "--python", PYTHON_VERSION, ".venv"], cwd=stage, on_line=on_line)

    (stage / _ENV_STAMP).unlink(missing_ok=True)
    run([str(venv_python(stage)), "ModuleUpdate.py", "--yes"], cwd=stage, on_line=on_line)
    # ModuleUpdate ignores pip's exit code, so a failed install looks like a successful one. Check
    # the way Generate.py will: without this, every generation would stop on "press enter to install"
    try:
        run([str(venv_python(stage)), "-c", _CHECK_REQUIREMENTS], cwd=stage)
    except StageError as e:
        raise StageError("Archipelago's requirements didn't all install, so the stage can't generate. "
                         "Run it again to retry the install.\n" + str(e).split("\n", 1)[-1]) from e

    (stage / _ENV_STAMP).write_text(json.dumps({"requirements": _requirements_hash(stage)}) + "\n")
    return True
