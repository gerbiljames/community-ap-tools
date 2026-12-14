"""The Community AP meta.yaml, and fitting it to the games a generation has.

The meta file lives at the root of the community-ap-tools repository, and `cap` downloads it from
there on each run, so a change to it reaches every `cap` without a new release. The last download
is kept, for when the download fails.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml

from .. import __version__

from ..config import Config

DEFAULT_META_URL = Config.meta_url

# Settings in a game's section that aren't options, but Generate.py still accepts
_NON_OPTION_KEYS = {"triggers"}


class MetaError(Exception):
    pass


def parse_meta(text: str, name: str) -> dict[Any, Any]:
    """The meta file in `text`. Raises ValueError unless it is one."""
    try:
        meta = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"{name} isn't valid YAML: {e}") from e
    if not isinstance(meta, dict) or "meta_description" not in meta:
        raise ValueError(f"{name} isn't a meta file: it needs a `meta_description`.")
    return meta


def load_meta(path: Path) -> dict[Any, Any]:
    return parse_meta(path.read_text(encoding="utf-8-sig"), str(path))


@dataclass
class MetaSource:
    """The meta file a run uses."""

    path: Path
    description: str
    warning: str | None = None


def _short_hash(path: Path) -> str:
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


def download_meta(cache_dir: Path, url: str = DEFAULT_META_URL,
                  transport: httpx.BaseTransport | None = None) -> MetaSource:
    """The Community AP meta.yaml, downloaded if it changed since the last run. If the download
    fails, the last one is used, with a warning. A download that isn't a meta file never replaces
    it."""
    path = cache_dir / "meta.yaml"
    state_path = cache_dir / "meta.json"
    try:
        state = json.loads(state_path.read_text())
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    try:
        load_meta(path)
        saved = True
    except (OSError, ValueError):
        saved = False

    def describe() -> str:
        return f"Community AP meta.yaml (sha256 {_short_hash(path)})"

    def fall_back(reason: str) -> MetaSource:
        if not saved:
            raise MetaError(
                f"Couldn't download the Community AP meta.yaml from {url}: {reason}. "
                "Use --meta FILE to use a meta file of your own."
            )
        when = str(state.get("downloaded_at", "an earlier run"))[:10]
        return MetaSource(path, describe(), warning=(
            f"Couldn't check for a newer Community AP meta.yaml ({reason}), so using the one "
            f"downloaded on {when}."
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
        return MetaSource(path, describe())
    if response.status_code != 200:
        return fall_back(f"the server answered {response.status_code}")
    try:
        parse_meta(response.content.decode("utf-8-sig"), url)
    except (UnicodeDecodeError, ValueError):
        return fall_back("what it sent isn't a meta file")

    _write_atomically(path, response.content)
    state = {
        "url": url,
        "etag": response.headers.get("etag"),
        "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _write_atomically(state_path, (json.dumps(state, indent=2) + "\n").encode())
    return MetaSource(path, describe())


def resolve_meta(meta_path: Path | None, cache_dir: Path, url: str = DEFAULT_META_URL) -> MetaSource:
    """The meta file to use: `meta_path` if given, otherwise the downloaded Community AP one."""
    if meta_path is not None:
        try:
            load_meta(meta_path)
        except (OSError, ValueError) as e:
            raise MetaError(str(e)) from e
        return MetaSource(meta_path, str(meta_path))
    return download_meta(cache_dir, url)


@dataclass
class FilteredMeta:
    meta: dict[Any, Any]
    dropped_games: list[str] = field(default_factory=list)
    dropped_options: list[tuple[str, str]] = field(default_factory=list)


def filter_meta(meta: dict[Any, Any], games: dict[str, list[str]]) -> FilteredMeta:
    """Keeps only the sections and options Generate.py can apply.

    Generate.py stops with an error on a meta section for a game that isn't installed, or on an
    option the game doesn't have, so the lobby's generator drops sections for games it doesn't
    have. This also drops unknown options, so that a meta.yaml written for another version of a
    world doesn't stop the generation.
    """
    result = FilteredMeta(meta={})
    for section, content in meta.items():
        if section == "meta_description" or section is None:
            result.meta[section] = copy.deepcopy(content)
            continue
        if section not in games:
            result.dropped_games.append(str(section))
            continue
        if content is None:
            # Every option commented out: Generate.py would stop on a section with nothing in it
            continue
        if not isinstance(content, dict):
            result.meta[section] = copy.deepcopy(content)
            continue

        known = set(games[section]) | _NON_OPTION_KEYS
        kept = {}
        for option, value in content.items():
            if option in known:
                kept[option] = copy.deepcopy(value)
            else:
                result.dropped_options.append((str(section), str(option)))
        # A section left empty would only make Generate.py warn about it for every YAML
        if kept:
            result.meta[section] = kept
    return result


def write_meta(meta: dict[Any, Any], path: Path) -> None:
    path.write_text(yaml.safe_dump(meta, sort_keys=False, allow_unicode=True), encoding="utf-8")
