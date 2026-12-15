"""ROMs: some games can't generate without their original ROM, which the user has to provide.

The user keeps their ROMs in one folder. Before generating, the stage works out which ROMs the
room's games need (see rom_helper.py), matches them against that folder with Archipelago's own
checks, and writes the ones it finds into the run's host.yaml.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import rom_helper
from .stage import StageError, archipelago_env, venv_python


@dataclass
class RomNeed:
    setting: str
    """Where host.yaml keeps it, such as lttp_options.rom_file"""
    games: list[str]
    description: str
    file_name: str
    """The name Archipelago gives the file, which helps tell which ROM it means"""
    status: str
    """ok (host.yaml already had it), found (in the ROM folder), invalid (host.yaml's file is wrong) or missing"""
    path: str | None

    @property
    def missing(self) -> bool:
        return self.status in ("missing", "invalid")


def check_roms(stage: Path, games: set[str], rom_dir: Path, user_dir: Path | None = None) -> list[RomNeed]:
    """The ROMs the games need, with the ones found in rom_dir saved to the host.yaml in the run's
    user folder."""
    if not games:
        return []
    with tempfile.TemporaryDirectory(prefix="cap-roms-") as tmp:
        games_file = Path(tmp) / "games.json"
        games_file.write_text(json.dumps(sorted(games)))
        proc = subprocess.run(
            [str(venv_python(stage)), str(Path(rom_helper.__file__)), str(games_file), str(rom_dir)],
            cwd=stage,
            env=archipelago_env(user_dir),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
    for line in proc.stdout.splitlines():
        if line.startswith(rom_helper.MARKER):
            return [RomNeed(**need) for need in json.loads(line[len(rom_helper.MARKER):])]
    output = (proc.stdout + proc.stderr).strip().splitlines()[-20:]
    raise StageError("Couldn't check which ROMs the room needs:\n" + "\n".join(output))


def add_to_rom_dir(source: Path, rom_dir: Path) -> Path:
    """Copies a ROM the user pointed at into the ROM folder, so it's found next time too."""
    source = source.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"{source} isn't a file")
    rom_dir = rom_dir.expanduser().resolve()
    if source.is_relative_to(rom_dir):
        return source
    rom_dir.mkdir(parents=True, exist_ok=True)
    target = rom_dir / source.name
    n = 1
    while target.exists():
        target = rom_dir / f"{source.stem} ({n}){source.suffix}"
        n += 1
    shutil.copy2(source, target)
    return target


def describe(need: RomNeed) -> str:
    return f"{', '.join(need.games)}: {need.description} ({need.file_name})"
