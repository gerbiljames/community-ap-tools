"""Option limits: the lowest and highest value number options may take while a room generates.

limits.yaml names, for each game, number options and the lowest and highest value to allow:

    Jigsaw:
      number_of_pieces:
        max: 500

While generating, the option's range is narrowed to that, so random values roll within it, and a
YAML asking for a value outside it gets the nearest allowed value instead of failing. The lobby
still checks YAMLs against the worlds' own ranges.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from .community import CommunityFileError, Source, download

_LIMIT_KEYS = {"min", "max"}


class LimitsError(CommunityFileError):
    pass


@dataclass(frozen=True)
class Limit:
    min: int | None = None
    max: int | None = None


OptionLimits = dict[str, dict[str, Limit]]


def _bound(value: Any, where: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where} must be a whole number, not {value!r}.")
    return value


def parse_limits(text: str, name: str) -> OptionLimits:
    """The limits in `text`. Raises ValueError unless it's a valid option limits file."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"{name} isn't valid YAML: {e}") from e
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{name} isn't an option limits file: it should map games to their options.")
    limits: OptionLimits = {}
    for game, options in raw.items():
        if not isinstance(game, str) or not isinstance(options, dict) or not options:
            raise ValueError(f"{name}: {game!r} should map option names to their limits.")
        for option, limit in options.items():
            where = f"{name}: {game}: {option}"
            if not isinstance(option, str) or not isinstance(limit, dict) or not limit:
                raise ValueError(f"{where} should have a `min`, a `max` or both.")
            unknown = set(limit) - _LIMIT_KEYS
            if unknown:
                raise ValueError(f"{where} has {', '.join(map(str, sorted(unknown)))}, but only `min` and "
                                 "`max` are understood.")
            parsed = Limit(_bound(limit.get("min"), f"{where}: min"), _bound(limit.get("max"), f"{where}: max"))
            if parsed.min is not None and parsed.max is not None and parsed.min > parsed.max:
                raise ValueError(f"{where}: min is more than max.")
            limits.setdefault(game, {})[option] = parsed
    return limits


def load_limits(path: Path) -> OptionLimits:
    return parse_limits(path.read_text(encoding="utf-8-sig"), str(path))


def download_limits(cache_dir: Path, url: str, transport: httpx.BaseTransport | None = None) -> Source:
    """The Community AP limits.yaml, downloaded if it changed since the last run."""
    return download(cache_dir, "limits.yaml", url, parse_limits, "Community AP limits.yaml", "--limits",
                    transport)


def resolve_limits(limits_path: Path | None, no_limits: bool, cache_dir: Path, url: str) -> Source | None:
    """The limits file to use: `limits_path` if given, none with `no_limits`, otherwise the
    downloaded Community AP one."""
    if no_limits:
        return None
    if limits_path is not None:
        try:
            load_limits(limits_path)
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise LimitsError(str(e)) from e
        return Source(limits_path, str(limits_path))
    return download_limits(cache_dir, url)


@dataclass
class FittedLimits:
    """The limits that apply to a room's worlds."""

    ranges: dict[str, dict[str, tuple[int, int]]] = field(default_factory=dict)
    """For each game and option, the range it is narrowed to while generating"""
    described: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def fit_limits(limits: OptionLimits, games: set[str], options: dict[str, list[str]],
                ranges: dict[str, dict[str, tuple[int, int]]]) -> FittedLimits:
    """The limits for `games`, checked against the worlds' options and their ranges. Limits for
    games nobody in the room plays are left out without a word, as the meta file's are."""
    fitted = FittedLimits()
    for game, game_limits in limits.items():
        if game not in games or game not in options:
            continue
        for option, limit in game_limits.items():
            if option not in options[game]:
                fitted.warnings.append(f"Left out the limit for {game}: {option}, which this world doesn't have")
                continue
            if option not in ranges.get(game, {}):
                fitted.warnings.append(f"Left out the limit for {game}: {option}, which isn't a number option")
                continue
            start, end = ranges[game][option]
            low = start if limit.min is None else max(start, limit.min)
            high = end if limit.max is None else min(end, limit.max)
            if low > high:
                fitted.warnings.append(
                    f"Left out the limit for {game}: {option}: this world only allows {start}–{end}, so it "
                    "would leave no values"
                )
                continue
            if (low, high) == (start, end):
                continue
            fitted.ranges.setdefault(game, {})[option] = (low, high)
            fitted.described.append(f"{game}: {option} {_describe_range(low, high, start, end)}")
    return fitted


def _describe_range(low: int, high: int, start: int, end: int) -> str:
    if low == start:
        return f"at most {high} (was up to {end})"
    if high == end:
        return f"at least {low} (was from {start})"
    return f"{low}–{high} (was {start}–{end})"


def write_fitted(fitted: FittedLimits, path: Path) -> Path:
    """Writes the limits for the generation's bootstrap to read."""
    path.write_text(json.dumps({
        game: {option: {"min": low, "max": high} for option, (low, high) in options.items()}
        for game, options in fitted.ranges.items()
    }, indent=2) + "\n")
    return path
