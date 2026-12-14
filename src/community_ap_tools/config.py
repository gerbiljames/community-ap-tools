"""Where the tools keep their settings, login tokens and working files."""

from __future__ import annotations

import json
import os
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
    stage_dir: str = field(default_factory=lambda: str(data_dir() / "archipelago"))
    runs_dir: str = field(default_factory=lambda: str(data_dir() / "runs"))
    rom_dir: str = field(default_factory=lambda: str(data_dir() / "roms"))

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
        path.write_text(json.dumps(asdict(self), indent=2) + "\n")


@dataclass
class Credential:
    token: str
    username: str


def normalize_lobby_url(url: str) -> str:
    """Just the lobby's address, such as https://lobby.example.com, from any URL on the lobby.

    The lobby is served from the root of its site, so a room page's URL works too."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url.lstrip("/")
    split = urlsplit(url)
    return urlunsplit((split.scheme, split.netloc.lower(), "", "", ""))


class Credentials:
    """Login tokens, one per lobby, in a file only the user can read."""

    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "credentials.json"

    def _read(self) -> dict[str, dict[str, str]]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def _write(self, data: dict[str, dict[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Created with 0600 rather than chmod-ed afterwards, so the token is never readable by others
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data, indent=2) + "\n")
        os.chmod(self.path, 0o600)

    def get(self, lobby_url: str) -> Credential | None:
        entry = self._read().get(normalize_lobby_url(lobby_url))
        if not entry:
            return None
        return Credential(token=entry["token"], username=entry.get("username", "?"))

    def set(self, lobby_url: str, credential: Credential) -> None:
        data = self._read()
        data[normalize_lobby_url(lobby_url)] = asdict(credential)
        self._write(data)

    def remove(self, lobby_url: str) -> bool:
        data = self._read()
        removed = data.pop(normalize_lobby_url(lobby_url), None) is not None
        if removed:
            self._write(data)
        return removed
