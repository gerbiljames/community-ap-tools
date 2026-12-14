"""The steps of a generation: get the room's files, put them in the stage, and run Generate.py.

The wizard and the `cap gen` commands both use these, and only differ in how they show progress.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from ..lobby.client import LobbyClient, ProgressCallback
from . import list_games as list_games_module
from .meta import FilteredMeta, filter_meta, load_meta, write_meta
from .limits import FittedLimits, fit_limits, load_limits, write_fitted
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
    # Backslashes and colons could make a path on Windows (a folder, or a drive like C:)
    if not name or name in (".", "..") or "\\" in name or ":" in name:
        return None
    return name


def _extract_flat(zip_path: Path, dest: Path, suffix: str, prefix: str = "") -> list[Path]:
    """Extracts the `suffix` files under `prefix` in the zip into `dest`, without their folders."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    extracted = []
    taken: set[str] = set()
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            name = _safe_name(info.filename)
            if not name or not name.lower().endswith(suffix):
                continue
            # Names that differ only in case would be one file on Windows and macOS
            stem, n = name[: -len(suffix)], 2
            while name.lower() in taken:
                name = f"{stem} ({n}){suffix}"
                n += 1
            taken.add(name.lower())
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
    # Recorded before anything changes, so that an install cut short (Ctrl-C, a full disk) still
    # gets cleaned up next time rather than leaving apworlds behind that nothing removes
    new = [a.name for a in apworlds]
    installed_list.write_text(json.dumps(sorted(set(previous) | set(new))) + "\n")
    for name in previous:
        if _safe_name(name) == name:
            (custom / name).unlink(missing_ok=True)

    for apworld in apworlds:
        shutil.copy2(apworld, custom / apworld.name)
    installed_list.write_text(json.dumps(new) + "\n")


def stage_version(stage: Path) -> str | None:
    """Archipelago's version in the stage, as Utils.py has it."""
    try:
        match = re.search(r'^__version__ = "([^"]+)"', (stage / "Utils.py").read_text(), re.MULTILINE)
    except FileNotFoundError:
        return None
    return match.group(1) if match else None


@dataclass
class StageWorlds:
    options: dict[str, list[str]]
    """Each game the stage knows, with its option names"""
    ranges: dict[str, dict[str, tuple[int, int]]] = field(default_factory=dict)
    """Each game's number options, with their lowest and highest values"""


def list_games(stage: Path) -> StageWorlds:
    """Games the stage knows with the custom_worlds it has now, and each game's options."""
    script = Path(list_games_module.__file__)
    proc = subprocess.run(
        [str(venv_python(stage)), str(script)],
        cwd=stage,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    ranges: dict[str, dict[str, tuple[int, int]]] = {}
    for line in proc.stdout.splitlines():
        if line.startswith(list_games_module.RANGES_MARKER):
            raw = json.loads(line[len(list_games_module.RANGES_MARKER):])
            ranges = {game: {o: (r[0], r[1]) for o, r in options.items()} for game, options in raw.items()}
        if line.startswith(list_games_module.MARKER):
            return StageWorlds(json.loads(line[len(list_games_module.MARKER):]), ranges)
    output = (proc.stdout + proc.stderr).strip().splitlines()[-20:]
    raise StageError("Couldn't load Archipelago's worlds in the stage:\n" + "\n".join(output))


def prepare_meta(meta_path: Path, games: dict[str, list[str]], players_dir: Path) -> FilteredMeta:
    filtered = filter_meta(load_meta(meta_path), games)
    write_meta(filtered.meta, players_dir / "meta.yaml")
    return filtered


def room_games(players_dir: Path) -> set[str]:
    """The games the room's YAMLs can roll, including every game a YAML gives a weight above 0."""
    games: set[str] = set()
    for path in sorted(players_dir.glob("*.yaml")):
        if path.name == "meta.yaml":
            continue
        try:
            documents = list(yaml.safe_load_all(path.read_text(encoding="utf-8-sig")))
        except (yaml.YAMLError, UnicodeDecodeError):
            continue  # Generate.py reports broken YAMLs itself
        for document in documents:
            if not isinstance(document, dict):
                continue
            game = document.get("game")
            if isinstance(game, str):
                games.add(game)
            elif isinstance(game, dict):
                games.update(str(name) for name, weight in game.items() if weight)
    return games


# A world class's game, when it's written out as text: `game = "Hades"` or `game: str = "Hades"`
_GAME_LINE = re.compile(r"""^\s+game(?:\s*:\s*[\w\[\]."]+)?\s*=\s*(["'])(.+?)\1\s*(?:#.*)?$""", re.M)


def apworld_games(path: Path) -> set[str] | None:
    """The game names an apworld could be for, or None if it can't be told without loading it.

    The apworld's archipelago.json says it when it has one. Manual worlds build theirs from
    data/game.json. Otherwise any `game = "..."` line in its code is a candidate."""
    try:
        with zipfile.ZipFile(path) as z:
            files = {PurePosixPath(n).parts[1:]: n for n in z.namelist() if len(PurePosixPath(n).parts) > 1}

            if ("archipelago.json",) in files:
                game = _json_member(z, files[("archipelago.json",)]).get("game")
                if isinstance(game, str) and game:
                    return {game}

            if ("data", "game.json") in files:
                table = _json_member(z, files[("data", "game.json")])
                creator = table.get("creator", table.get("player"))
                if isinstance(table.get("game"), str) and isinstance(creator, str):
                    return {f"Manual_{table['game']}_{creator}"}

            games = set()
            for parts, name in files.items():
                if len(parts) == 1 and parts[0].endswith(".py"):
                    code = z.read(name).decode("utf-8", "replace")
                    games.update(m.group(2) for m in _GAME_LINE.finditer(code))
            return games or None
    except (zipfile.BadZipFile, OSError):
        return None


def _json_member(z: zipfile.ZipFile, name: str) -> dict[str, Any]:
    try:
        data = json.loads(z.read(name).decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@dataclass
class ApworldSelection:
    used: list[Path]
    """apworlds for games the room's YAMLs use"""
    unknown: list[Path]
    """apworlds that don't show which game they're for, so they're installed to be safe"""
    skipped: list[Path]
    """apworlds for games nobody in the room plays"""
    broken: list[Path] = field(default_factory=list)
    """apworlds that aren't valid zips: never installed, because one stops Archipelago loading any world"""
    installed_all: bool = False
    """True when a room game had no world, so every apworld was installed after all"""

    @property
    def installed(self) -> list[Path]:
        return self.used + self.unknown + (self.skipped if self.installed_all else [])


def _is_valid_zip(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as z:
            z.namelist()
        return True
    except (zipfile.BadZipFile, OSError):
        return False


def select_apworlds(apworlds: list[Path], games: set[str]) -> ApworldSelection:
    """Keeps the apworlds the room needs: loading every apworld makes each generation far slower."""
    selection = ApworldSelection(used=[], unknown=[], skipped=[])
    for apworld in apworlds:
        if not _is_valid_zip(apworld):
            selection.broken.append(apworld)
            continue
        candidates = apworld_games(apworld)
        if candidates is None:
            selection.unknown.append(apworld)
        elif candidates & games:
            selection.used.append(apworld)
        else:
            selection.skipped.append(apworld)
    return selection


@dataclass
class Preparation:
    meta: FilteredMeta
    apworlds: ApworldSelection
    limits: FittedLimits
    limits_path: Path | None
    """The limits for the generations to apply, or None when none apply"""
    games: set[str]
    """Games in the room's YAMLs"""
    missing_games: set[str]
    """Games in the room's YAMLs that no world handles, even with every apworld installed"""


def prepare_generation(stage: Path, files: RoomFiles, meta_path: Path, limits_path: Path | None) -> Preparation:
    """Gets the stage ready to generate the room: its apworlds, the meta file, the option limits
    and host.yaml."""
    from .parallel import ensure_host_yaml

    wanted = room_games(files.players_dir)
    selection = select_apworlds(files.apworlds, wanted)
    install_apworlds(stage, selection.installed)
    worlds = list_games(stage)
    if wanted - set(worlds.options) and selection.skipped:
        # A game's apworld was missed, so fall back to installing everything
        selection.installed_all = True
        install_apworlds(stage, selection.installed)
        worlds = list_games(stage)
    # Only the room's games: a section for any other game makes Generate.py warn, for every YAML,
    # that the YAML doesn't have that game
    room_worlds = {game: options for game, options in worlds.options.items() if game in wanted}
    filtered = prepare_meta(meta_path, room_worlds, files.players_dir)
    limits = load_limits(limits_path) if limits_path else {}
    fitted = fit_limits(limits, wanted, worlds.options, worlds.ranges)
    # Kept out of the players folder, where Generate.py would read it as a YAML
    fitted_path = files.run_dir / "limits.json"
    fitted_path.unlink(missing_ok=True)
    if fitted.ranges:
        write_fitted(fitted, fitted_path)
    ensure_host_yaml(stage)
    return Preparation(meta=filtered, apworlds=selection, limits=fitted,
                       limits_path=fitted_path if fitted.ranges else None,
                       games=wanted, missing_games=wanted - set(worlds.options))


def describe_apworlds(selection: ApworldSelection) -> str:
    if selection.installed_all:
        return (f"Installed all {len(selection.installed)} apworlds, because a game in the room "
                "wasn't matched to one (generation will be slower)")
    used = ", ".join(sorted(a.stem for a in selection.used)) or "none"
    text = f"Using {len(selection.used)} apworld(s) for the room's games: {used}"
    if selection.unknown:
        text += f"; and {len(selection.unknown)} that don't show which game they're for"
    if selection.skipped:
        text += f" ({len(selection.skipped)} others not needed)"
    return text


def preparation_warnings(prepared: Preparation) -> list[str]:
    """Problems with the room's worlds that the user should know about before generating."""
    warnings = []
    warnings.extend(prepared.limits.warnings)
    if prepared.apworlds.broken:
        names = ", ".join(sorted(a.name for a in prepared.apworlds.broken))
        warnings.append(f"Left out apworlds that aren't valid zips, so would stop Archipelago loading: {names}")
    if prepared.missing_games:
        warnings.append("No world for " + ", ".join(sorted(prepared.missing_games))
                        + ": those YAMLs will fail to generate")
    return warnings


def summarize_room(info: dict[str, Any]) -> dict[str, int]:
    """How many YAMLs the room has for each game, most first."""
    counts: dict[str, int] = {}
    for yaml in info.get("yamls", []):
        game = yaml.get("game") or "?"
        counts[game] = counts.get(game, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())))
