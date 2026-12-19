"""Files the community keeps in the community-ap-tools repository: the meta file, the host
settings, the option limits and the patches for apworlds.

`cap` downloads each on every run, so a change to one reaches every `cap` without a new release.
The last download is kept, for when a download fails.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from .. import __version__
from ..config import Config

if TYPE_CHECKING:
    from .patches import PatchSet


class CommunityFileError(Exception):
    pass


@dataclass
class Source:
    """A file a run uses, and how to show where it came from."""

    path: Path
    description: str
    warning: str | None = None


def short_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:7]


def _write_atomically(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def download(cache_dir: Path, name: str, url: str, check: Callable[[str, str], object], label: str,
             flag: str | None, transport: httpx.BaseTransport | None = None) -> Source:
    """The file at `url`, downloaded if it changed since the last run and kept in `cache_dir` as
    `name`. If the download fails, the last one is used, with a warning. A download that `check`
    rejects never replaces it.

    `check(text, name)` raises ValueError unless the text is a valid file of its kind. `label` names
    the file in messages, and `flag` is the option that uses a file of the user's own instead, if any.
    """
    path = cache_dir / name
    state_path = cache_dir / f"{name}.json"
    try:
        state = json.loads(state_path.read_text())
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    try:
        check(path.read_text(encoding="utf-8-sig"), str(path))
        saved = True
    except (OSError, UnicodeDecodeError, ValueError):
        saved = False

    def describe() -> str:
        return f"{label} (sha256 {short_hash(path)})"

    def fall_back(reason: str) -> Source:
        if not saved:
            raise CommunityFileError(
                f"Couldn't download the {label} from {url}: {reason}."
                + (f" Use {flag} FILE to use a file of your own." if flag else "")
            )
        when = str(state.get("downloaded_at", "an earlier run"))[:10]
        return Source(path, describe(), warning=(
            f"Couldn't check for a newer {label} ({reason}), so using the one downloaded on {when}."
        ))

    headers = {"User-Agent": f"community-ap-tools/{__version__}"}
    if saved and state.get("url") == url and isinstance(state.get("etag"), str):
        headers["If-None-Match"] = state["etag"]
    try:
        with httpx.Client(timeout=15, follow_redirects=True, transport=transport) as http:
            response = http.get(url, headers=headers)
    except httpx.HTTPError as e:
        return fall_back(f"{e}" or type(e).__name__)

    if response.status_code == 304 and saved:
        return Source(path, describe())
    if response.status_code != 200:
        return fall_back(f"the server answered {response.status_code}")
    try:
        check(response.content.decode("utf-8-sig"), url)
    except (UnicodeDecodeError, ValueError):
        return fall_back(f"what it sent isn't a valid {name}")

    _write_atomically(path, response.content)
    state = {
        "url": url,
        "etag": response.headers.get("etag"),
        "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _write_atomically(state_path, (json.dumps(state, indent=2) + "\n").encode())
    return Source(path, describe())


@dataclass
class ResolvedFiles:
    """The meta file, host settings, option limits and patches a run uses."""

    meta: Source
    host: Source
    limits: Source | None
    """None when the run uses no option limits"""
    patches: PatchSet | None = None
    """None when the run uses no patches"""

    @property
    def limits_path(self) -> Path | None:
        return self.limits.path if self.limits else None

    @property
    def warnings(self) -> list[str]:
        return [s.warning for s in (self.meta, self.host, self.limits, self.patches) if s and s.warning]


@dataclass
class CommunityFiles:
    """What a run asked for: files of the user's own, or the community's, downloaded."""

    meta_path: Path | None = None
    limits_path: Path | None = None
    no_limits: bool = False
    patches_dir: Path | None = None
    no_patches: bool = False
    host_path: Path | None = None

    def resolve(self, config: Config) -> ResolvedFiles:
        from .meta import resolve_meta
        from .host import resolve_host
        from .limits import resolve_limits
        from .patches import resolve_patches

        cache = config.community_cache_dir()
        meta = resolve_meta(self.meta_path, cache, config.community_file_url("meta.yaml"))
        host = resolve_host(self.host_path, cache, config.community_file_url("host.yaml"))
        limits = resolve_limits(self.limits_path, self.no_limits, cache,
                                  config.community_file_url("limits.yaml"))
        patches = resolve_patches(self.patches_dir, self.no_patches, cache, config.community_file_url("patches/"))
        return ResolvedFiles(meta, host, limits, patches)
