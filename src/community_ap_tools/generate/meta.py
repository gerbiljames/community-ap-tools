"""The Community AP meta.yaml, and fitting it to the games a generation has."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from .community import CommunityFileError, Source, download

# Settings in a game's section that aren't options, but Generate.py still accepts
_NON_OPTION_KEYS = {"triggers"}


class MetaError(CommunityFileError):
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


def download_meta(cache_dir: Path, url: str, transport: httpx.BaseTransport | None = None) -> Source:
    """The Community AP meta.yaml, downloaded if it changed since the last run."""
    return download(cache_dir, "meta.yaml", url, parse_meta, "Community AP meta.yaml", "--meta", transport)


def resolve_meta(meta_path: Path | None, cache_dir: Path, url: str) -> Source:
    """The meta file to use: `meta_path` if given, otherwise the downloaded Community AP one."""
    if meta_path is not None:
        try:
            load_meta(meta_path)
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise MetaError(str(e)) from e
        return Source(meta_path, str(meta_path))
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
