"""The steps of a generation: get the room's files, put them in the stage, and run Generate.py.

The wizard and the `cap gen` commands both use these, and only differ in how they show progress.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable

import yaml

from ..lobby.client import LobbyClient, ProgressCallback
from . import list_games as list_games_module
from .host import merge_host
from .meta import FilteredMeta, filter_meta, load_meta, write_meta
from .limits import FittedLimits, fit_limits, load_limits, write_fitted
from .patches import PatchResult, PatchSet, apply_patches
from .stage import StageError, archipelago_env, venv_python

# apworlds the tool put in the stage's custom_worlds, so that the next room starts clean
class GenerationError(Exception):
    """No generation of the room succeeded."""


@dataclass
class RoomFiles:
    run_dir: Path
    players_dir: Path
    apworlds: list[Path]
    yaml_count: int
    fetch_all_apworlds: Callable[[], list[Path]] | None = None
    """Downloads every apworld the room enables in place of `apworlds`, when those are only the
    ones the lobby says its YAMLs use. None when there are no more to get."""

    @property
    def user_dir(self) -> Path:
        """Archipelago's user folder for generating these files: see stage.archipelago_env"""
        return self.run_dir / "archipelago"


def run_dir_for(runs_dir: Path, room_id: str) -> Path:
    return runs_dir / room_id


def new_work_folder(parent: Path) -> Path:
    """A new folder for one run's files and generations, named for when it started. Made in one step,
    so two caps starting together never share one."""
    parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in range(1, 1000):
        folder = parent / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue
    raise OSError(f"Couldn't make a new folder in {parent}")


def tidy_work_folder(folder: Path) -> None:
    """After a run: the downloaded zips and the room's apworlds go, as the ones the generations used
    are kept in archipelago/worlds. A run that never started a generation leaves nothing."""
    if not any(folder.glob("gen-*")):
        shutil.rmtree(folder, ignore_errors=True)
        return
    for name in ("downloads", "apworlds"):
        shutil.rmtree(folder / name, ignore_errors=True)


def _safe_name(member: str) -> str | None:
    """The file name of a zip member, or None if it isn't a plain file name."""
    name = PurePosixPath(member).name
    # Backslashes and colons could make a path on Windows (a folder, or a drive like C:)
    if not name or name in (".", "..") or "\\" in name or ":" in name:
        return None
    # Windows doesn't allow control characters, such as tabs, in file names. A space rather than "_"
    # because it sorts as early as they do: Archipelago numbers the players in file name order
    return re.sub(r"[\x00-\x1f]", " ", name)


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
    run_dir: Path,
    yamls_progress: ProgressCallback | None = None,
    apworlds_progress: ProgressCallback | None = None,
) -> RoomFiles:
    """Downloads the room's YAMLs and the apworlds they use into `run_dir`, and unpacks them there.
    The client has to stay open for as long as the files' `fetch_all_apworlds` may be called."""
    downloads = run_dir / "downloads"

    yamls_zip = client.download_yamls(room_id, downloads / "yamls.zip", yamls_progress)
    players = _extract_flat(yamls_zip, run_dir / "Players", ".yaml")

    def unpack(apworlds_zip: Path) -> list[Path]:
        return _extract_flat(apworlds_zip, run_dir / "apworlds", ".apworld", prefix=_APWORLDS_PREFIX)

    def fetch_all() -> list[Path]:
        return unpack(client.download_all_apworlds(room_id, downloads / "all-apworlds.zip"))

    apworlds = unpack(client.download_used_apworlds(room_id, downloads / "apworlds.zip", apworlds_progress))
    return RoomFiles(run_dir=run_dir, players_dir=run_dir / "Players", apworlds=apworlds, yaml_count=len(players),
                     fetch_all_apworlds=fetch_all)


class LocalFilesError(Exception):
    """A zip given instead of a lobby room can't be used."""


_APWORLDS_PREFIX = "custom_worlds/"


def _check_zip(path: Path, what: str) -> None:
    if not path.is_file():
        raise LocalFilesError(f"There's no file at {path}")
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
    except (zipfile.BadZipFile, OSError) as e:
        raise LocalFilesError(f"{path} isn't a zip, so it can't be the {what}: {e}") from e
    if what == "YAMLs" and not any(n.lower().endswith(".yaml") for n in names):
        raise LocalFilesError(f"{path} has no YAMLs in it")


def local_run_dir(runs_dir: Path, yamls_zip: Path, apworlds_zip: Path | None) -> Path:
    """The run folder for zips given instead of a room: named after the YAMLs zip, plus a hash of
    both, so the same zips use the same folder. Raises LocalFilesError if they can't be used."""
    yamls_zip, apworlds_zip = yamls_zip.expanduser(), apworlds_zip.expanduser() if apworlds_zip else None
    _check_zip(yamls_zip, "YAMLs")
    if apworlds_zip:
        _check_zip(apworlds_zip, "apworlds")
    digest = hashlib.sha256()
    for path in (yamls_zip, apworlds_zip):
        digest.update(path.read_bytes() if path else b"")
        digest.update(b"\0")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", yamls_zip.stem).strip("-.")[:40] or "yamls"
    return runs_dir / f"local-{stem}-{digest.hexdigest()[:8]}"


def unpack_local(yamls_zip: Path, apworlds_zip: Path | None, run_dir: Path) -> RoomFiles:
    """Unpacks zips downloaded from a lobby room's page into `run_dir`, as fetch_room unpacks the
    ones it downloads. The apworlds zip is the lobby's, with the apworlds in custom_worlds/, or any
    zip of apworlds."""
    yamls_zip, apworlds_zip = yamls_zip.expanduser(), apworlds_zip.expanduser() if apworlds_zip else None
    _check_zip(yamls_zip, "YAMLs")
    if apworlds_zip:
        _check_zip(apworlds_zip, "apworlds")
    players = _extract_flat(yamls_zip, run_dir / "Players", ".yaml")
    apworlds: list[Path] = []
    if apworlds_zip:
        with zipfile.ZipFile(apworlds_zip) as z:
            lobby_layout = any(n.startswith(_APWORLDS_PREFIX) for n in z.namelist())
        apworlds = _extract_flat(apworlds_zip, run_dir / "apworlds", ".apworld",
                                 prefix=_APWORLDS_PREFIX if lobby_layout else "")
    else:
        shutil.rmtree(run_dir / "apworlds", ignore_errors=True)
    return RoomFiles(run_dir=run_dir, players_dir=run_dir / "Players", apworlds=apworlds, yaml_count=len(players))


def yaml_game_counts(players_dir: Path) -> dict[str, int]:
    """How many YAMLs there are for each game, most first, as summarize_room counts a room's. A
    YAML that rolls between games counts as "A or B"."""
    counts: dict[str, int] = {}
    for path in sorted(players_dir.glob("*.yaml")):
        if path.name == "meta.yaml":
            continue
        try:
            documents = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8-sig")) if d is not None]
        except (yaml.YAMLError, UnicodeDecodeError):
            documents = []
        # A YAML that can't be read still counts, as "?": Generate.py reports what's wrong with it
        for document in documents or [None]:
            game = document.get("game") if isinstance(document, dict) else None
            if isinstance(game, dict):
                rolled = sorted(str(name) for name, weight in game.items() if weight)
                game = " or ".join(rolled) if rolled else None
            label = game if isinstance(game, str) and game else "?"
            counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())))


def install_apworlds(user_dir: Path, apworlds: list[Path]) -> None:
    """Makes the apworlds the ones in the run's Archipelago user folder, which its generations load."""
    worlds = user_dir / "worlds"
    if worlds.exists():
        shutil.rmtree(worlds)
    worlds.mkdir(parents=True)
    for apworld in apworlds:
        try:
            # The room's own copy, unless it's on another drive
            os.link(apworld, worlds / apworld.name)
        except OSError:
            shutil.copy2(apworld, worlds / apworld.name)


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
    sources: dict[str, str | None] = field(default_factory=dict)
    """Each game's apworld file name, or None for a world that isn't from an apworld"""


def list_games(stage: Path, user_dir: Path | None = None) -> StageWorlds:
    """Games the stage knows, with the apworlds in the user folder's worlds/, and each game's options."""
    script = Path(list_games_module.__file__)
    proc = subprocess.run(
        [str(venv_python(stage)), str(script)],
        cwd=stage,
        env=archipelago_env(user_dir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    ranges: dict[str, dict[str, tuple[int, int]]] = {}
    sources: dict[str, str | None] = {}
    for line in proc.stdout.splitlines():
        if line.startswith(list_games_module.SOURCES_MARKER):
            sources = json.loads(line[len(list_games_module.SOURCES_MARKER):])
        if line.startswith(list_games_module.RANGES_MARKER):
            raw = json.loads(line[len(list_games_module.RANGES_MARKER):])
            ranges = {game: {o: (r[0], r[1]) for o, r in options.items()} for game, options in raw.items()}
        if line.startswith(list_games_module.MARKER):
            return StageWorlds(json.loads(line[len(list_games_module.MARKER):]), ranges, sources)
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

    The apworld's archipelago.json names it when it has one, and manual worlds build theirs from
    data/game.json. Both count, because they can disagree: a manual world's archipelago.json can
    name the game differently from the one it registers. Without either, any `game = "..."` line
    in its code is a candidate."""
    try:
        with zipfile.ZipFile(path) as z:
            files = {PurePosixPath(n).parts[1:]: n for n in z.namelist() if len(PurePosixPath(n).parts) > 1}
            games = set()

            if ("archipelago.json",) in files:
                game = _json_member(z, files[("archipelago.json",)]).get("game")
                if isinstance(game, str) and game:
                    games.add(game)

            if ("data", "game.json") in files:
                table = _json_member(z, files[("data", "game.json")])
                creator = table.get("creator", table.get("player"))
                if isinstance(table.get("game"), str) and isinstance(creator, str):
                    games.add(f"Manual_{table['game']}_{creator}")

            if games:
                return games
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
    found_by_loading: list[Path] = field(default_factory=list)
    """apworlds that didn't name a room game but turned out to hold one, once every apworld was
    loaded: installed instead of all of them"""

    @property
    def installed(self) -> list[Path]:
        if self.installed_all:
            return self.used + self.unknown + self.skipped
        return self.used + self.unknown + self.found_by_loading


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
    patches: PatchResult = field(default_factory=PatchResult)
    """The community's patches applied to the room's apworlds, and why any weren't"""


def _find_missed_apworlds(stage: Path, user_dir: Path, selection: ApworldSelection, wanted: set[str]) -> StageWorlds:
    """A room game's apworld wasn't recognised. Loads every apworld to find it, then installs just
    the ones that hold room games: each generation loads every installed apworld, so leaving all
    of them in makes every generation far slower."""
    selection.installed_all = True
    install_apworlds(user_dir, selection.installed)
    everything = list_games(stage, user_dir)

    by_name = {a.name: a for a in selection.skipped}
    found = sorted({by_name[source] for game, source in everything.sources.items()
                    if game in wanted and source in by_name})
    if not found:
        return everything  # Still missing, or the sources weren't reported: keep everything
    selection.installed_all = False
    selection.found_by_loading = found
    install_apworlds(user_dir, selection.installed)
    narrowed = list_games(stage, user_dir)
    if (wanted & set(everything.options)) - set(narrowed.options):
        # One of them needs another apworld to load, so keep them all
        selection.found_by_loading = []
        selection.installed_all = True
        install_apworlds(user_dir, selection.installed)
        return everything
    return narrowed


def _install_needed(stage: Path, user_dir: Path, apworlds: list[Path],
                    wanted: set[str]) -> tuple[ApworldSelection, StageWorlds]:
    """Installs the apworlds that the wanted games need, and loads them to see what they hold."""
    selection = select_apworlds(apworlds, wanted)
    install_apworlds(user_dir, selection.installed)
    worlds = list_games(stage, user_dir)
    if wanted - set(worlds.options) and selection.skipped:
        worlds = _find_missed_apworlds(stage, user_dir, selection, wanted)
    return selection, worlds


def prepare_generation(stage: Path, files: RoomFiles, meta_path: Path, limits_path: Path | None,
                       patches: PatchSet | None = None,
                       on_fetch_all: Callable[[set[str]], None] | None = None,
                       host_path: Path | None = None) -> Preparation:
    """Gets the run's folder ready to generate the room with the stage: the apworlds and host.yaml
    in its Archipelago user folder, with the patches applied and the community's host
    settings merged in, the meta file and the option limits.

    `on_fetch_all` is called with the games that have no world before every apworld in the room is
    downloaded to look for them."""
    from .parallel import ensure_host_yaml

    user_dir = files.user_dir
    wanted = room_games(files.players_dir)
    selection, worlds = _install_needed(stage, user_dir, files.apworlds, wanted)
    missing = wanted - set(worlds.options)
    if missing and files.fetch_all_apworlds:
        # The lobby goes by the game names in its index. One that's named differently there, or an
        # apworld that only loads alongside another, needs the rest of the room's apworlds
        if on_fetch_all:
            on_fetch_all(missing)
        files.apworlds = files.fetch_all_apworlds()
        selection, worlds = _install_needed(stage, user_dir, files.apworlds, wanted)
    patched = apply_patches(patches, wanted, worlds.sources, user_dir / "worlds") if patches else PatchResult()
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
    ensure_host_yaml(stage, user_dir)
    if host_path:
        merge_host(host_path, user_dir / "host.yaml")
    return Preparation(meta=filtered, apworlds=selection, limits=fitted,
                       limits_path=fitted_path if fitted.ranges else None,
                       games=wanted, missing_games=wanted - set(worlds.options), patches=patched)


def describe_fetch_all(missing: set[str]) -> str:
    return f"No world for {', '.join(sorted(missing))} yet: downloading every apworld in the room to look for it"


def describe_apworlds(selection: ApworldSelection) -> str:
    if selection.installed_all:
        return (f"Installed all {len(selection.installed)} apworlds, because a game in the room "
                "wasn't matched to one (generation will be slower)")
    used = ", ".join(sorted(a.stem for a in selection.used)) or "none"
    text = f"Using {len(selection.used)} apworld(s) for the room's games: {used}"
    if selection.found_by_loading:
        found = ", ".join(sorted(a.stem for a in selection.found_by_loading))
        text += (f"; and {len(selection.found_by_loading)} that name their game differently, "
                 f"found by loading every apworld: {found}")
    if selection.unknown:
        text += f"; and {len(selection.unknown)} that don't show which game they're for"
    if selection.skipped:
        text += f" ({len(selection.skipped) - len(selection.found_by_loading)} others not needed)"
    return text


def preparation_warnings(prepared: Preparation) -> list[str]:
    """Problems with the room's worlds that the user should know about before generating."""
    warnings = []
    warnings.extend(prepared.limits.warnings)
    warnings.extend(prepared.patches.warnings)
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
