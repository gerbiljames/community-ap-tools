"""Rolls meta file options the way Generate.py does, and prints what went wrong as JSON.

Runs with the checkout's Python, in the checkout, for check_worlds.py. It's given a meta file, and
rolls each option in it with Generate.py's own functions, so a value passes here when Archipelago
would accept it. Only those options are rolled, so a world's own problems aren't blamed on the meta
file, and nothing is generated, so no ROMs are needed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

MARKER = "CAP_ROLL_JSON:"


def reason(error: BaseException) -> str:
    """The error with what caused it, which is where Archipelago says what's wrong with a value."""
    parts = []
    current: BaseException | None = error
    while current is not None:
        parts.append(str(current) or type(current).__name__)
        current = current.__cause__
    return ": ".join(parts)


def check_triggers(game: str, triggers: Any, check: Any, roll_triggers: Any, options: dict[str, Any]) -> list[str]:
    """Sets off each trigger and checks the options it sets."""
    errors = []
    for n, trigger in enumerate(triggers, 1):
        where = f"{game}: trigger {n}"
        try:
            setting_it_off = {trigger["option_name"]: trigger["option_result"]}
            named = [*setting_it_off, *(name.lstrip("+-") for name in trigger["options"].get(game, {}))]
            unknown = [name for name in named if name not in options]
            if unknown:
                errors.append(f"{where}: the newest version has no option called {', '.join(unknown)}")
                continue
            check(game, setting_it_off)
            check(game, roll_triggers({"name": "Check", game: setting_it_off}, [trigger], set())[game])
        except KeyError as e:
            errors.append(f"{where}: it has no {e}")
        except Exception as e:
            errors.append(f"{where}: {reason(e)}")
    return errors


def main() -> None:
    sys.path[0] = os.getcwd()
    sys.path.append(str(Path(__file__).resolve().parents[1] / "src" / "community_ap_tools" / "generate"))
    from run_generate import use_user_dir  # type: ignore[import-not-found]

    use_user_dir()
    import settings  # type: ignore[import-not-found]

    settings.no_gui = True
    # Errors stay on: they say why a world didn't load
    logging.disable(logging.WARNING)

    import Generate  # type: ignore[import-not-found]
    from BaseClasses import PlandoOptions  # type: ignore[import-not-found]
    from Utils import parse_yaml  # type: ignore[import-not-found]
    from worlds import AutoWorldRegister  # type: ignore[import-not-found]

    def check(game: str, section: dict[str, Any]) -> None:
        options = AutoWorldRegister.world_types[game].options_dataclass.type_hints
        for name in section:
            Generate.handle_option(argparse.Namespace(game=game, name="Check"), section, name, options[name],
                                   PlandoOptions.bosses)

    with open(sys.argv[1], encoding="utf-8") as f:
        meta = parse_yaml(f.read())
    errors = []
    for game, section in meta.items():
        world = AutoWorldRegister.world_types.get(game)
        if world is None or not isinstance(section, dict):
            continue
        options = world.options_dataclass.type_hints
        for name, value in section.items():
            if name == "triggers":
                errors += check_triggers(game, value, check, Generate.roll_triggers, options)
            elif name in options:
                # Weights: each value they can pick has to work
                weighted = isinstance(value, dict) and options[name].supports_weighting
                for choice in value if weighted else [value]:
                    try:
                        check(game, {name: choice})
                    except Exception as e:
                        errors.append(f"{game}: {name}: {choice!r} isn't accepted: {reason(e)}")
    print(MARKER + json.dumps(errors), flush=True)


if __name__ == "__main__":
    main()
