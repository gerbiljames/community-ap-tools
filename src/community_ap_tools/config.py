"""Where the tools keep their settings, login tokens and working files."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import platformdirs

APP_NAME = "community-ap-tools"

DEFAULT_REPO_URL = "https://github.com/gerbiljames/Archipelago-Crystal.git"
DEFAULT_BRANCH = "community-ap"


def config_dir() -> Path:
    return Path(os.environ.get("CAP_CONFIG_DIR") or platformdirs.user_config_path(APP_NAME))


def data_dir() -> Path:
    return Path(os.environ.get("CAP_DATA_DIR") or platformdirs.user_data_path(APP_NAME))


@dataclass
class Config:
    lobby_url: str | None = None
    repo_url: str = DEFAULT_REPO_URL
    branch: str = DEFAULT_BRANCH
    # Each branch's checkout of Archipelago is in here, in a folder for its repository
    stages_dir: str = field(default_factory=lambda: str(data_dir() / "stages"))
    runs_dir: str = field(default_factory=lambda: str(data_dir() / "runs"))
    rom_dir: str = field(default_factory=lambda: str(data_dir() / "roms"))
    # Where the community's meta.yaml, host.yaml, limits.yaml and patches are downloaded from
    community_url: str = "https://raw.githubusercontent.com/gerbiljames/community-ap-tools/main/"

    def community_file_url(self, name: str) -> str:
        return self.community_url.rstrip("/") + "/" + name

    def community_cache_dir(self) -> Path:
        return data_dir() / "community"

    @classmethod
    def path(cls) -> Path:
        return config_dir() / "config.json"

    @classmethod
    def load(cls) -> Config:
        try:
            raw = json.loads(cls.path().read_text())
        except FileNotFoundError:
            return cls()
        known = {f.name for f in fields(cls)}
        config = cls(**{k: v for k, v in raw.items() if k in known})
        if config.lobby_url:
            config.lobby_url = normalize_lobby_url(config.lobby_url)
        return config

    def save(self) -> None:
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Written beside it, then moved into place: another cap reading it at the same moment sees
        # the old file or the new one, never half of one
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(asdict(self), indent=2) + "\n")
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


@dataclass
class Credential:
    token: str
    username: str


def normalize_lobby_url(url: str) -> str:
    """Just the lobby's address, such as https://lobby.example.com, from any URL on the lobby.

    The lobby is served from the root of its site, so a room page's URL works too. Anything that
    doesn't change which lobby it is (a user name and password, the default port, case) is dropped,
    so that one lobby always has one saved login."""
    url = url.strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url.lstrip("/")
    split = urlsplit(url)
    host = split.hostname or ""
    if ":" in host:
        host = f"[{host}]"  # IPv6
    try:
        port = split.port
    except ValueError:
        port = None
    if port and port != {"http": 80, "https": 443}.get(split.scheme):
        host += f":{port}"
    return urlunsplit((split.scheme, host, "", "", ""))


class Credentials:
    """Login tokens, one per lobby, in a file only the user can read."""

    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "credentials.json"

    def _read(self) -> dict[str, dict[str, str]]:
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (ValueError, OSError):
            return {}  # Unreadable: treated as logged out, and replaced by the next login
        if not isinstance(data, dict):
            return {}
        return {url: entry for url, entry in data.items()
                if isinstance(entry, dict) and isinstance(entry.get("token"), str)}

    def _write(self, data: dict[str, dict[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Written to a new file that only the user can read (mkstemp makes it 0600), then moved
        # into place: the token is never readable by others, and a crash can't leave half a file
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".credentials-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(data, indent=2) + "\n")
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    @contextlib.contextmanager
    def _locked(self):
        """One change at a time, so that two `cap`s logging in at once both keep their login."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            import fcntl
        except ImportError:  # Windows
            yield
            return
        with open(self.path.with_name(self.path.name + ".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def get(self, lobby_url: str) -> Credential | None:
        entry = self._read().get(normalize_lobby_url(lobby_url))
        if not entry:
            return None
        return Credential(token=entry["token"], username=entry.get("username") or "?")

    def set(self, lobby_url: str, credential: Credential) -> None:
        with self._locked():
            data = self._read()
            data[normalize_lobby_url(lobby_url)] = asdict(credential)
            self._write(data)

    def remove(self, lobby_url: str) -> bool:
        with self._locked():
            data = self._read()
            removed = data.pop(normalize_lobby_url(lobby_url), None) is not None
            if removed:
                self._write(data)
        return removed
