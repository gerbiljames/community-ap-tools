"""The Community AP host.yaml, and merging it into the one a run generates with."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import yaml

from .community import CommunityFileError, Source, download


class HostError(CommunityFileError):
    pass


def parse_host(text: str, name: str) -> dict[str, dict[str, Any]]:
    """The host settings in `text`. Raises ValueError unless they're sections of settings."""
    try:
        host = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"{name} isn't valid YAML: {e}") from e
    if host is None:
        return {}
    if not isinstance(host, dict):
        raise ValueError(f"{name} isn't a host.yaml: it should map sections to their settings.")
    for section, values in host.items():
        if not isinstance(section, str) or not isinstance(values, dict):
            raise ValueError(f"{name}: {section!r} should map settings to their values.")
    return host


def load_host(path: Path) -> dict[str, dict[str, Any]]:
    return parse_host(path.read_text(encoding="utf-8-sig"), str(path))


def download_host(cache_dir: Path, url: str, transport: httpx.BaseTransport | None = None) -> Source:
    """The Community AP host.yaml, downloaded if it changed since the last run."""
    return download(cache_dir, "host.yaml", url, parse_host, "Community AP host.yaml", "--host", transport)


def resolve_host(host_path: Path | None, cache_dir: Path, url: str) -> Source:
    """The host settings to use: `host_path` if given, otherwise the downloaded Community AP ones."""
    if host_path is not None:
        try:
            load_host(host_path)
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise HostError(str(e)) from e
        return Source(host_path, str(host_path))
    return download_host(cache_dir, url)


def _merge(base: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in changes.items():
        current = merged.get(key)
        merged[key] = _merge(current, value) if isinstance(current, dict) and isinstance(value, dict) else value
    return merged


def merge_host(host_path: Path, target: Path) -> None:
    """Sets the settings in `host_path` in the run's host.yaml, and keeps the rest of it."""
    base = load_host(target) if target.exists() else {}
    merged = _merge(base, load_host(host_path))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(merged, sort_keys=False, allow_unicode=True), encoding="utf-8")
