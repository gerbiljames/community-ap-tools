"""The Community AP meta.yaml, and fitting it to the games a generation has."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

# Settings in a game's section that aren't options, but Generate.py still accepts
_NON_OPTION_KEYS = {"triggers"}


def bundled_meta_path() -> Path:
    return Path(str(resources.files(__package__).joinpath("meta.yaml")))


def load_meta(path: Path | None = None) -> dict[Any, Any]:
    meta = yaml.safe_load((path or bundled_meta_path()).read_text(encoding="utf-8-sig"))
    if not isinstance(meta, dict) or "meta_description" not in meta:
        raise ValueError(f"{path or 'meta.yaml'} isn't a meta file: it needs a `meta_description`.")
    return meta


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
