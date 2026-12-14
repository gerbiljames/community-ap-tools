"""Prints the games the staged Archipelago knows, with their option names, as JSON.

Runs with the stage's Python, in the stage, after the room's apworlds were put in custom_worlds.
It has to be its own process: Generate.py refuses to run once `worlds` was imported.
"""

import json
import logging
import os
import sys

MARKER = "CAP_GAMES_JSON:"


def main() -> None:
    sys.path.insert(0, os.getcwd())
    # Loading the worlds logs a lot, and only the JSON is wanted
    logging.disable(logging.WARNING)

    from worlds import AutoWorldRegister

    games = {
        name: sorted(world.options_dataclass.type_hints)
        for name, world in AutoWorldRegister.world_types.items()
    }
    print(MARKER + json.dumps(games), flush=True)


if __name__ == "__main__":
    main()
