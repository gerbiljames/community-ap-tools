"""Prints the games the staged Archipelago knows, with their option names and the range of each
number option, as JSON.

Runs with the stage's Python, in the stage, after the room's apworlds were put in custom_worlds.
It has to be its own process: Generate.py refuses to run once `worlds` was imported.
"""

import json
import logging
import os
import sys

MARKER = "CAP_GAMES_JSON:"
RANGES_MARKER = "CAP_RANGES_JSON:"
# Each game's apworld file name, or null for a world that isn't from an apworld
SOURCES_MARKER = "CAP_SOURCES_JSON:"


def main() -> None:
    sys.path.insert(0, os.getcwd())
    # This script's folder is still on the path, after the stage's
    from run_generate import use_user_dir  # type: ignore[import-not-found]

    use_user_dir()
    # Loading the worlds logs a lot, and only the JSON is wanted
    logging.disable(logging.WARNING)

    from Options import Range
    from worlds import AutoWorldRegister

    games = {
        name: sorted(world.options_dataclass.type_hints)
        for name, world in AutoWorldRegister.world_types.items()
    }
    ranges = {
        name: {
            option_name: [option.range_start, option.range_end]
            for option_name, option in world.options_dataclass.type_hints.items()
            # Checked through the class's own ancestors: issubclass goes through Option's ABC
            # machinery, which takes seconds over the thousands of options a big room loads
            if Range in getattr(option, "__mro__", ())
        }
        for name, world in AutoWorldRegister.world_types.items()
    }
    sources = {
        name: os.path.basename(str(world.zip_path)) if getattr(world, "zip_path", None) else None
        for name, world in AutoWorldRegister.world_types.items()
    }
    print(SOURCES_MARKER + json.dumps(sources), flush=True)
    print(RANGES_MARKER + json.dumps(ranges), flush=True)
    print(MARKER + json.dumps(games), flush=True)


if __name__ == "__main__":
    main()
