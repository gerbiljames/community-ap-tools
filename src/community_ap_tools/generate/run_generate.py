"""Runs Generate.py for `cap`, with the option limits applied and triggers made safe.

Runs with the stage's Python, in the stage, so it only uses Python's own modules and Archipelago's,
never `cap`'s. It turns off Archipelago's file picker: a missing ROM or other required file then
fails straight away, rather than opening a window for each generation running at once.

Neither change can be made before Generate.py starts, because it refuses to run once `worlds` was
imported. So an import hook makes them the moment `worlds` has loaded every world, the room's
apworlds included, which is before any YAML is read:
- it applies the option limits;
- it fills in the game's default for an option a trigger checks but a YAML leaves out. Archipelago
  would otherwise set that option to nothing, which fails the YAML: a trigger in the meta file,
  such as one turning clear hints into ambiguous ones, would break every YAML that doesn't
  mention hints.
"""

from __future__ import annotations

import copy
import importlib.machinery
import json
import logging
import os
import runpy
import sys
from typing import Any, Callable

# Where `cap` wrote the limits for this room, if any
LIMITS_ENV = "CAP_OPTION_LIMITS"
USER_DIR_ENV = "CAP_USER_DIR"


def use_user_dir() -> None:
    """Points Archipelago's user folder at the run's own, when cap gives one: custom worlds come from
    its worlds/, host.yaml and the logs are there. Archipelago keeps the folder in
    Utils.user_path.cached_path; it must be set before `worlds` is imported, which reads it."""
    folder = os.environ.get(USER_DIR_ENV)
    if not folder:
        return
    os.makedirs(os.path.join(folder, "worlds"), exist_ok=True)
    import Utils  # type: ignore[import-not-found]

    Utils.user_path.cached_path = folder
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

    def from_text(cls: Any, text: str) -> Any:
        # Archipelago only reads these for a range starting at 0, which a minimum changes
        if text.lower() in ("true", "false"):
            return cls(option.from_text(text).value)  # type: ignore[attr-defined]
        return option.from_text.__func__(cls, text)  # type: ignore[attr-defined]

    def custom_range(cls: Any, text: str) -> Any:
        # Archipelago rejects a random-range-X-Y that reaches outside the option's range
        parts = text.split("-")
        try:
            parts[-2:] = [str(fit(int(part))) for part in parts[-2:]]
        except ValueError:
            pass  # Archipelago's own error says what's wrong with it
        return option.custom_range.__func__(cls, "-".join(parts))  # type: ignore[attr-defined]

    attrs = {
        "range_start": low,
        "range_end": high,
        "default": fit(getattr(option, "default", None)),
        "__init__": __init__,
        "from_text": classmethod(from_text),
        "custom_range": classmethod(custom_range),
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


def default_value(option: type) -> Any:
    """The option's default as a YAML would write it: the name for a choice or toggle, such as
    `clear` or `false`, otherwise the value itself."""
    default = getattr(option, "default", None)
    names = getattr(option, "name_lookup", None)
    if isinstance(default, int) and not isinstance(default, bool) and isinstance(names, dict) and default in names:
        return names[default]
    return default


def fill_trigger_defaults(weights: dict[str, Any], triggers: Any, world_types: dict[str, Any]) -> list[str]:
    """Gives each option the triggers check in a game's section its default, where the YAML leaves
    it out. Changes `weights`, and returns the options it filled in, as `game: option`."""
    filled = []
    for trigger in triggers if isinstance(triggers, list) else []:
        if not isinstance(trigger, dict):
            continue
        game, name = trigger.get("option_category"), trigger.get("option_name")
        if not isinstance(game, str) or not isinstance(name, str):
            continue
        section = weights.get(game)
        world = world_types.get(game)
        if not isinstance(section, dict) or name in section or world is None:
            continue
        option = world.options_dataclass.type_hints.get(name)
        if option is not None:
            section[name] = default_value(option)
            filled.append(f"{game}: {name}")
    return filled


def _fill_defaults_before_triggers(generate: dict[str, Any], world_types: dict[str, Any]) -> None:
    """Wraps Generate.py's roll_triggers, which its roll_settings looks up each time it's called."""
    roll_triggers = generate.get("roll_triggers")
    if not callable(roll_triggers):
        return

    def roll_triggers_with_defaults(weights: dict[str, Any], triggers: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            weights = copy.deepcopy(weights)
            filled = fill_trigger_defaults(weights, triggers, world_types)
        except Exception:  # never fail a YAML that Archipelago itself would have read
            filled = []
        if filled:
            logging.info(f"cap: using the default for {', '.join(filled)}, which a trigger checks "
                         f"but {weights.get('name', 'a YAML')!r} leaves out")
        return roll_triggers(weights, triggers, *args, **kwargs)

    generate["roll_triggers"] = roll_triggers_with_defaults


def _generate_globals() -> dict[str, Any] | None:
    """Generate.py's own globals, from the frame running it: run as a script, it isn't a module."""
    frame = sys._getframe()
    while frame is not None:
        if os.path.basename(frame.f_code.co_filename) == "Generate.py" and "roll_settings" in frame.f_globals:
            return frame.f_globals
        frame = frame.f_back
    return None


def _report(change: dict[str, Any]) -> None:
    print(APPLIED_MARKER + json.dumps(change), flush=True)


class _PrepareWhenWorldsLoad:
    """Finds `worlds` as Python would, then once it has run, applies the limits and makes
    triggers fill in defaults."""

    def __init__(self, limits: dict[str, dict[str, dict[str, int]]] | None):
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

            if limits:
                apply_limits(AutoWorldRegister.world_types, limits, _report)
            generate = _generate_globals()
            if generate is not None:
                _fill_defaults_before_triggers(generate, AutoWorldRegister.world_types)

        loader.exec_module = exec_and_limit  # type: ignore[method-assign]
        return spec


def main() -> None:
    # Python puts this script's folder first on the path; Archipelago's modules come from the stage
    sys.path[0] = os.getcwd()
    use_user_dir()
    import settings  # type: ignore[import-not-found]

    settings.no_gui = True
    limits = None
    limits_path = os.environ.get(LIMITS_ENV)
    if limits_path:
        with open(limits_path, encoding="utf-8") as f:
            limits = json.load(f)
    sys.meta_path.insert(0, _PrepareWhenWorldsLoad(limits))
    sys.argv = ["Generate.py", *sys.argv[1:]]
    runpy.run_path("Generate.py", run_name="__main__")


if __name__ == "__main__":
    main()
