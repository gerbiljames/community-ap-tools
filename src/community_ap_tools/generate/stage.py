"""Keeping checkouts of Archipelago, each with a Python env, ready to generate with: one for each
branch, so caps on different branches never touch each other's.

The checkouts belong to the tool: every update resets one to its branch on the remote, so anything
edited in it by hand is lost. Nothing a run changes goes in a checkout: each run has its own
Archipelago user folder (see archipelago_env), so caps can share one.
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
    """Another `cap` is using the checkout, on a system where only one can use it at a time."""


SHARED_LOCKS = sys.platform != "win32"
"""Whether caps can share a checkout. Windows' msvcrt locks have no shared mode, so there one cap at
a time uses each checkout."""


def _lock(fd: int, exclusive: bool, wait: bool) -> bool:
    """Locks `fd`, or changes its lock to `exclusive` or shared. False if another process holds it
    and `wait` is False."""
    if sys.platform == "win32":
        import msvcrt

        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if not wait:
                    return False
                time.sleep(0.5)
    import fcntl

    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if wait else fcntl.LOCK_NB))
        return True
    except BlockingIOError:
        return False


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        with contextlib.suppress(OSError):
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def _open_lock(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.open(path, os.O_RDWR | os.O_CREAT, 0o644)


@contextlib.contextmanager
def _held(path: Path, on_wait: Callable[[], None] | None = None) -> Iterator[None]:
    """Holds the lock at `path` to this process, waiting for it if another has it."""
    fd = _open_lock(path)
    try:
        if not _lock(fd, exclusive=True, wait=False):
            if on_wait:
                on_wait()
            _lock(fd, exclusive=True, wait=True)
        yield
    finally:
        os.close(fd)  # Also lets go of the lock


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
    behind: int = 0
    """Commits the branch has that the checkout doesn't: another cap was generating with it, so it
    wasn't updated"""

    @property
    def python(self) -> Path:
        return venv_python(self.path)


def archipelago_env(user_dir: Path | None) -> dict[str, str]:
    """The environment for running Archipelago with `user_dir` as its user folder: where it reads
    custom worlds (from worlds/) and host.yaml, and writes its logs. Each run has its own, so one
    run's apworlds and ROM paths never reach another's generations."""
    from .run_generate import USER_DIR_ENV

    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    env.pop(USER_DIR_ENV, None)
    if user_dir is not None:
        env[USER_DIR_ENV] = str(user_dir)
    return env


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


def _slug(text: str) -> str:
    """`text` as a folder name: a repository's owner__name, or a branch name."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", text.replace("/", "__")).strip("._-")[:60] or "_"
    # Kept apart from names that only look the same once made safe
    if safe != text.replace("/", "__") or "__" in text:
        safe += "-" + hashlib.sha256(text.encode()).hexdigest()[:8]
    return safe


def repo_folder(stages_dir: Path, repo_url: str) -> Path:
    """Where a repository's checkouts are, each branch in its own folder. Git names can't start
    with a dot or end in .lock, so .repo.git and the .lock files never clash with a branch's."""
    return stages_dir / _slug(repo_name(repo_url))


def checkout_dir(stages_dir: Path, repo_url: str, branch: str) -> Path:
    """The branch's checkout, where it generates."""
    return repo_folder(stages_dir, repo_url) / _slug(branch)


class Checkout:
    """This cap's use of one branch's checkout of Archipelago.

    Any number of caps generate with a checkout at once: each holds its lock shared from picking it
    until its generations end. Moving it to a new commit, or installing its dependencies, needs the
    lock to itself, so while another cap is generating with it, it stays at the commit that cap's
    generations are using. The operating system lets go of the lock when the process ends, however
    it ends, so a crashed cap never leaves a checkout held.

    Each repository's history is fetched once, into .repo.git beside its checkouts, which are git
    worktrees of it.
    """

    def __init__(self, stages_dir: Path, repo_url: str, branch: str) -> None:
        self.repo_url = repo_url
        self.branch = branch
        self.path = checkout_dir(stages_dir, repo_url, branch)
        folder = self.path.parent
        self._git_dir = folder / ".repo.git"
        self._repo_lock = folder / ".repo.lock"
        self._lock_path = self.path.with_name(self.path.name + ".lock")
        self._fd: int | None = None
        self._exclusive = False

    def __enter__(self) -> Checkout:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # Also lets go of the lock
            self._fd = None

    @property
    def target(self) -> str:
        return f"refs/remotes/origin/{self.branch}"

    def exists(self) -> bool:
        return (self.path / ".git").exists()

    def update(self, progress: ProgressCallback | None = None) -> StageInfo:
        """Fetches the branch, then moves the checkout to its newest commit, cloning it the first
        time. While another cap is generating with the checkout, it's left at its commit instead:
        the returned info says how many commits behind it is."""
        def waiting(what: str) -> Callable[[], None]:
            return lambda: progress(f"Waiting for another cap {what}", None) if progress else None

        with _held(self._repo_lock, waiting("to finish fetching")):
            self._fetch(_git_progress(progress))
        if self._fd is None:
            self._fd = _open_lock(self._lock_path)
        for _ in range(3):
            if _lock(self._fd, exclusive=True, wait=False):
                self._exclusive = True
                with _held(self._repo_lock, waiting("to finish fetching")):
                    self._check_out()
                return self.info()
            if not SHARED_LOCKS:
                raise StageBusy(self._busy())
            if not _lock(self._fd, exclusive=False, wait=False):
                waiting("to finish updating it")()
                _lock(self._fd, exclusive=False, wait=True)
            if self.exists() and env_is_current(self.path):
                return self.info(behind=self._behind())
            # The cap that had it didn't finish setting it up: try to do it here
            _unlock(self._fd)
        raise StageError(f"{describe_branch(self.branch, self.repo_url)} isn't set up, and another cap is using "
                         "it as it is: wait for that one to finish, then run again.")

    def use_as_is(self) -> StageInfo:
        """Holds the checkout as it is, without updating it."""
        if self._fd is None:
            self._fd = _open_lock(self._lock_path)
        if not _lock(self._fd, exclusive=not SHARED_LOCKS, wait=False):
            if not SHARED_LOCKS:
                raise StageBusy(self._busy())
            _lock(self._fd, exclusive=False, wait=True)
        if not self.exists() or not venv_python(self.path).exists():
            raise StageError(f"There's no checkout of {describe_branch(self.branch, self.repo_url)} yet: "
                             "run without --no-stage once.")
        return self.info()

    def ensure_env(self, on_line: LineCallback | None = None) -> bool:
        """Installs the checkout's dependencies if they changed, then shares it with other caps.
        Returns whether it installed anything."""
        if not self._exclusive:
            return False  # Another cap is using it: it was ready, or update() would have set it up
        installed = ensure_env(self.path, on_line=on_line)
        if SHARED_LOCKS and self._fd is not None:
            _lock(self._fd, exclusive=False, wait=True)
            self._exclusive = False
        return installed

    def info(self, behind: int = 0) -> StageInfo:
        return StageInfo(path=self.path, branch=self.branch, commit=git("rev-parse", "HEAD", cwd=self.path),
                         subject=git("log", "-1", "--format=%s", cwd=self.path), behind=behind)

    def _busy(self) -> str:
        return (f"Another cap is using {describe_branch(self.branch, self.repo_url)}. On Windows only one cap "
                "at a time can use a branch: wait for it to finish, or generate with another branch.")

    def _fetch(self, on_line: LineCallback | None) -> None:
        git_dir = self._git_dir
        if not (git_dir / "HEAD").exists():
            git_dir.mkdir(parents=True, exist_ok=True)
            git("init", "--bare", "--quiet", ".", cwd=git_dir)
            git("remote", "add", "origin", self.repo_url, cwd=git_dir)
        else:
            git("remote", "set-url", "origin", self.repo_url, cwd=git_dir)
        try:
            git("fetch", "--progress", "origin", f"+refs/heads/{self.branch}:{self.target}", cwd=git_dir,
                on_line=on_line)
        except StageError as e:
            if "couldn't find remote ref" in str(e):
                raise StageError(f"{repo_name(self.repo_url)} has no branch called {self.branch}.") from e
            raise

    def _check_out(self) -> None:
        if self.exists():
            git("reset", "--hard", "--quiet", self.target, cwd=self.path)
            return
        if self.path.exists():
            # A checkout whose setting up was cut short: it's the tool's own, so start it again
            shutil.rmtree(self.path)
        git("worktree", "prune", cwd=self._git_dir)
        git("worktree", "add", "--force", "-B", self.branch, str(self.path), self.target, cwd=self._git_dir)

    def _behind(self) -> int:
        try:
            return int(git("rev-list", "--count", f"HEAD..{self.target}", cwd=self.path))
        except (StageError, ValueError):
            return 0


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
