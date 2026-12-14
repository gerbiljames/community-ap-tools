"""Runs Generate.py for `cap`, with the option limits applied.

Runs with the stage's Python, in the stage, so it only uses Python's own modules and Archipelago's,
never `cap`'s. It turns off Archipelago's file picker: a missing ROM or other required file then
fails straight away, rather than opening a window for each generation running at once.

The limits can't be applied before Generate.py starts, because it refuses to run once `worlds` was
imported. So an import hook applies them the moment `worlds` has loaded every world, the room's
apworlds included, which is before any YAML is read.
"""

from __future__ import annotations

import importlib.machinery
import json
import os
import runpy
import sys
from typing import Any, Callable

# Where `cap` wrote the limits for this room, if any
LIMITS_ENV = "CAP_OPTION_LIMITS"
# Each value a limit changed is printed on a line of its own after this, as JSON, for `cap` to list
APPLIED_MARKER = "CAP_LIMIT_APPLIED:"


def limited_option(option: type, game: str, name: str, low: int, high: int,
                   report: Callable[[dict[str, Any]], None]) -> type:
    """A copy of a number option narrowed to `low`–`high`. A value outside it becomes the nearest
    one inside it, and is reported, instead of failing the YAML that asked for it.

    It's a subclass rather than a change to the option itself, because an option class can be
    shared: every world's progression_balancing is the same class, and a world's option can build
    on another world's. Code that checks for the original class still matches it.
    """
    low = max(option.range_start, low)  # type: ignore[attr-defined]
    high = min(option.range_end, high)  # type: ignore[attr-defined]

    def fit(value: Any) -> Any:
        if isinstance(value, int) and not isinstance(value, bool):
            return min(max(value, low), high)
        return value

    def __init__(self: Any, value: Any) -> None:
        fitted = fit(value)
        if fitted != value:
            report({"game": game, "option": name, "value": value, "applied": fitted})
        option.__init__(self, fitted)  # type: ignore[misc]

    attrs = {
        "range_start": low,
        "range_end": high,
        "default": fit(getattr(option, "default", None)),
        "__init__": __init__,
        "__module__": option.__module__,
        "__qualname__": option.__qualname__,
        "__doc__": option.__doc__,
    }
    return type(option)(option.__name__, (option,), attrs)


def apply_limits(world_types: dict[str, Any], limits: dict[str, dict[str, dict[str, int]]],
                 report: Callable[[dict[str, Any]], None]) -> None:
    """Puts the limited options in each world's own table of options, which is where Generate.py
    looks each one up."""
    for game, options in limits.items():
        world = world_types.get(game)
        if world is None:
            continue
        dataclass = world.options_dataclass
        if any(other is not world and other.options_dataclass is dataclass for other in world_types.values()):
            # Another world shares this table of options, so this one gets a table of its own
            dataclass = type(dataclass)(dataclass.__name__, (dataclass,), {
                "__module__": dataclass.__module__, "__qualname__": dataclass.__qualname__,
            })
            world.options_dataclass = dataclass
        type_hints = dataclass.type_hints
        for name, limit in options.items():
            option = type_hints.get(name)
            if option is not None:
                type_hints[name] = limited_option(option, game, name, limit["min"], limit["max"], report)


def _report(change: dict[str, Any]) -> None:
    print(APPLIED_MARKER + json.dumps(change), flush=True)


class _LimitWorldsWhenLoaded:
    """Finds `worlds` as Python would, then applies the limits once it has run."""

    def __init__(self, limits: dict[str, dict[str, dict[str, int]]]):
        self.limits = limits

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname != "worlds":
            return None
        sys.meta_path.remove(self)
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or spec.loader is None:
            return spec
        loader = spec.loader
        exec_module = loader.exec_module
        limits = self.limits

        def exec_and_limit(module: Any) -> None:
            exec_module(module)
            from worlds.AutoWorld import AutoWorldRegister

            apply_limits(AutoWorldRegister.world_types, limits, _report)

        loader.exec_module = exec_and_limit  # type: ignore[method-assign]
        return spec


def main() -> None:
    # Python puts this script's folder first on the path; Archipelago's modules come from the stage
    sys.path[0] = os.getcwd()
    import settings  # type: ignore[import-not-found]

    settings.no_gui = True
    limits_path = os.environ.get(LIMITS_ENV)
    if limits_path:
        with open(limits_path, encoding="utf-8") as f:
            sys.meta_path.insert(0, _LimitWorldsWhenLoaded(json.load(f)))
    sys.argv = ["Generate.py", *sys.argv[1:]]
    runpy.run_path("Generate.py", run_name="__main__")


if __name__ == "__main__":
    main()
