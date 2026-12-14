"""The steps of a generation: get the room's files, put them in the stage, and run Generate.py.

The wizard and the `cap gen` commands both use these, and only differ in how they show progress.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ..lobby.client import LobbyClient, ProgressCallback
from . import list_games as list_games_module
from .meta import FilteredMeta, filter_meta, load_meta, write_meta
from .stage import StageError, venv_python

# apworlds the tool put in the stage's custom_worlds, so that the next room starts clean
_INSTALLED_LIST = ".cap-installed.json"


class GenerationError(Exception):
    """No generation of the room succeeded."""


@dataclass
class RoomFiles:
    run_dir: Path
    players_dir: Path
    apworlds: list[Path]
    yaml_count: int


def run_dir_for(runs_dir: Path, room_id: str) -> Path:
    return runs_dir / room_id


def _safe_name(member: str) -> str | None:
    """The file name of a zip member, or None if it isn't a plain file name."""
    name = PurePosixPath(member).name
    if not name or name in (".", "..") or "\\" in name:
        return None
    return name


def _extract_flat(zip_path: Path, dest: Path, suffix: str, prefix: str = "") -> list[Path]:
    """Extracts the `suffix` files under `prefix` in the zip into `dest`, without their folders."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    extracted = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            name = _safe_name(info.filename)
            if not name or not name.lower().endswith(suffix):
                continue
            target = dest / name
            with z.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            extracted.append(target)
    return sorted(extracted)


def fetch_room(
    client: LobbyClient,
    room_id: str,
    runs_dir: Path,
    yamls_progress: ProgressCallback | None = None,
    apworlds_progress: ProgressCallback | None = None,
) -> RoomFiles:
    run_dir = run_dir_for(runs_dir, room_id)
    downloads = run_dir / "downloads"

    yamls_zip = client.download_yamls(room_id, downloads / "yamls.zip", yamls_progress)
    players = _extract_flat(yamls_zip, run_dir / "Players", ".yaml")

    apworlds_zip = client.download_apworlds(room_id, downloads / "apworlds.zip", apworlds_progress)
    apworlds = _extract_flat(apworlds_zip, run_dir / "apworlds", ".apworld", prefix="custom_worlds/")

    return RoomFiles(run_dir=run_dir, players_dir=run_dir / "Players", apworlds=apworlds, yaml_count=len(players))


def install_apworlds(stage: Path, apworlds: list[Path]) -> None:
    """Puts the room's apworlds in the stage's custom_worlds, replacing the last room's."""
    custom = stage / "custom_worlds"
    custom.mkdir(exist_ok=True)
    installed_list = custom / _INSTALLED_LIST
    try:
        previous = json.loads(installed_list.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        previous = []
    for name in previous:
        if _safe_name(name) == name:
            (custom / name).unlink(missing_ok=True)

    for apworld in apworlds:
        shutil.copy2(apworld, custom / apworld.name)
    installed_list.write_text(json.dumps([a.name for a in apworlds]) + "\n")


def stage_version(stage: Path) -> str | None:
    """Archipelago's version in the stage, as Utils.py has it."""
    try:
        match = re.search(r'^__version__ = "([^"]+)"', (stage / "Utils.py").read_text(), re.MULTILINE)
    except FileNotFoundError:
        return None
    return match.group(1) if match else None


def list_games(stage: Path) -> dict[str, list[str]]:
    """Games the stage knows with the custom_worlds it has now, and each game's option names."""
    script = Path(list_games_module.__file__)
    proc = subprocess.run(
        [str(venv_python(stage)), str(script)],
        cwd=stage,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    for line in proc.stdout.splitlines():
        if line.startswith(list_games_module.MARKER):
            return json.loads(line[len(list_games_module.MARKER):])
    output = (proc.stdout + proc.stderr).strip().splitlines()[-20:]
    raise StageError("Couldn't load Archipelago's worlds in the stage:\n" + "\n".join(output))


def prepare_meta(meta_path: Path | None, games: dict[str, list[str]], players_dir: Path) -> FilteredMeta:
    filtered = filter_meta(load_meta(meta_path), games)
    write_meta(filtered.meta, players_dir / "meta.yaml")
    return filtered


def prepare_generation(stage: Path, files: RoomFiles, meta_path: Path | None) -> FilteredMeta:
    """Gets the stage ready to generate the room: its apworlds, the meta file and host.yaml."""
    from .parallel import ensure_host_yaml

    install_apworlds(stage, files.apworlds)
    filtered = prepare_meta(meta_path, list_games(stage), files.players_dir)
    ensure_host_yaml(stage)
    return filtered


def summarize_room(info: dict[str, Any]) -> dict[str, int]:
    """How many YAMLs the room has for each game, most first."""
    counts: dict[str, int] = {}
    for yaml in info.get("yamls", []):
        game = yaml.get("game") or "?"
        counts[game] = counts.get(game, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())))
