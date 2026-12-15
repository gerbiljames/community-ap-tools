"""Finds the ROMs a room's games need to generate, and sets the ones it finds in host.yaml.

Runs with the stage's Python, in the stage, after the room's apworlds were put in custom_worlds:
    rom_helper.py GAMES_JSON_FILE ROM_DIR

A world needs a ROM to generate when it has a ROM setting (a file setting with expected MD5s)
and its own pre-generation check fails while that file is missing. Super Metroid, for one, has
a ROM setting but only reads it when a player applies their patch, so it needs nothing here.

For each ROM a game needs, the path in host.yaml is kept if that file passes the setting's own
check. Otherwise the files in ROM_DIR are tried, and the first that passes is saved to host.yaml.
Archipelago's file picker is turned off, so a missing file can never open a window.
"""

import json
import logging
import os
import sys

MARKER = "CAP_ROMS_JSON:"
# Larger files can't be a ROM any of these games use, and hashing them would be slow
MAX_ROM_SIZE = 256 * 1024 * 1024
_PROBE = os.path.join(os.sep, "cap-rom-probe", "does-not-exist")


def main() -> None:
    games_file, rom_dir = sys.argv[1], sys.argv[2]
    sys.path.insert(0, os.getcwd())
    # This script's folder is still on the path, after the stage's
    from run_generate import use_user_dir  # type: ignore[import-not-found]

    use_user_dir()
    logging.disable(logging.WARNING)

    import settings

    settings.no_gui = True

    from BaseClasses import MultiWorld
    from worlds import AutoWorldRegister
    from worlds.AutoWorld import World

    with open(games_file, encoding="utf-8") as f:
        games = json.load(f)
    host = settings.get_settings()
    candidates = _candidate_files(rom_dir)

    needs: dict[str, dict] = {}
    for game in sorted(games):
        world = AutoWorldRegister.world_types.get(game)
        if world is None or not _has_own_check(world, World):
            continue
        try:
            group = host[world.settings_key]
        except Exception:
            continue
        fields = _rom_fields(group, settings)
        if not fields or not _fails_without(world, group, fields, MultiWorld):
            continue
        for name, value in fields.items():
            key = f"{world.settings_key}.{name}"
            need = needs.setdefault(key, {
                "setting": key,
                "games": [],
                "description": type(value).description or name,
                "file_name": type(value).copy_to or os.path.basename(value),
                "status": "missing",
                "path": None,
                "_group": group,
                "_name": name,
                "_value": value,
            })
            need["games"].append(game)

    changed = False
    for need in needs.values():
        value = need.pop("_value")
        group = need.pop("_group")
        name = need.pop("_name")
        cls = type(value)
        current = value.resolve()
        if os.path.isfile(current):
            if _passes(cls, current):
                need.update(status="ok", path=current)
                continue
            need["status"] = "invalid"
            need["path"] = current
        for path in candidates:
            if _passes(cls, path):
                setattr(group, name, cls(path))
                need.update(status="found", path=path)
                changed = True
                break

    if changed:
        host.save()
    print(MARKER + json.dumps(list(needs.values())), flush=True)


def _candidate_files(rom_dir: str) -> list[str]:
    files = []
    if os.path.isdir(rom_dir):
        for root, _, names in os.walk(rom_dir):
            for name in sorted(names):
                path = os.path.abspath(os.path.join(root, name))
                try:
                    if os.path.isfile(path) and os.path.getsize(path) <= MAX_ROM_SIZE:
                        files.append(path)
                except OSError:
                    pass
    return sorted(files)


def _has_own_check(world, base) -> bool:
    return any("stage_assert_generate" in vars(c) for c in world.__mro__ if c is not base)


def _rom_fields(group, settings) -> dict:
    """The group's file settings that name the exact files they accept, which is what a ROM is."""
    fields = {}
    for name in type(group).get_type_hints():
        try:
            # Plain attribute access on a group opens a file picker for a missing required file
            value = object.__getattribute__(group, name)
        except AttributeError:
            continue
        if isinstance(value, settings.FilePath) and value.required and type(value).md5s:
            fields[name] = value
    return fields


def _fails_without(world, group, fields: dict, multiworld_cls) -> bool:
    """Whether the world's own pre-generation check fails while its ROM files are missing."""
    originals = {name: object.__getattribute__(group, name) for name in fields}
    try:
        for name, value in fields.items():
            setattr(group, name, type(value)(_PROBE))
        world.stage_assert_generate(multiworld_cls(0))
        return False
    except Exception:
        return True
    finally:
        for name, value in originals.items():
            setattr(group, name, value)


def _passes(cls, path: str) -> bool:
    try:
        cls.validate(path)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    main()
