"""Checks meta.yaml, limits.yaml and patches/ against the games' real worlds. CI runs it on every
change; to run it yourself: uv run python scripts/check_worlds.py

It uses the branch of Archipelago that `cap` generates with, and the newest version of each game
in the Archipelago index. It fails when:
- a game isn't in either, or its world doesn't load
- no version of the game has an option the meta file or the limits name. Options that only older
  versions have are fine, as rooms can still use those, and are listed
- Archipelago doesn't accept a value in the meta file
- a limit can't be applied
- a patch doesn't apply to a version it lists, or the patched world doesn't load
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from community_ap_tools.config import Config, data_dir
from community_ap_tools.generate.limits import fit_limits, load_limits
from community_ap_tools.generate.meta import load_meta, write_meta
from community_ap_tools.generate.patches import PatchSet, apply_patches, resolve_patches
from community_ap_tools.generate.pipeline import StageWorlds, list_games
from community_ap_tools.generate.stage import Checkout, archipelago_env, run, venv_python
from roll_meta import MARKER

ROOT = Path(__file__).resolve().parents[1]
INDEX_URL = "https://github.com/ionium-ap/Archipelago-index"


class CheckError(Exception):
    pass


def version_key(version: str) -> tuple[Any, ...]:
    """Sorts the index's versions, which are semver: 1.0.0-beta comes before 1.0.0, and 1.0.0+fix after."""
    rest, _, build = version.partition("+")
    release, _, pre = rest.partition("-")

    def parts(text: str) -> list[tuple[int, int, str]]:
        return [(1, int(p), "") if p.isdigit() else (2, 0, p) for p in re.findall(r"\d+|[A-Za-z]+", text)]

    return parts(release), not pre, parts(pre), parts(build)


@dataclass
class Release:
    """One version of a game's apworld in the index."""

    apworld: str
    version: str
    url: str
    sha256: str | None

    def download(self, cache: Path) -> Path:
        path = cache / f"{self.apworld}-{self.version}.apworld"
        if path.is_file() and self.sha256 in (None, hashlib.sha256(path.read_bytes()).hexdigest()):
            return path
        try:
            response = httpx.get(self.url, follow_redirects=True, timeout=60).raise_for_status()
        except httpx.HTTPError as e:
            raise CheckError(f"Couldn't download {self.apworld} {self.version}: {e}") from e
        digest = hashlib.sha256(response.content).hexdigest()
        if self.sha256 not in (None, digest):
            raise CheckError(f"{self.url} isn't the file the index lists: its sha256 is {digest}")
        cache.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)
        return path


def read_index(folder: Path, archipelago: str) -> dict[str, list[Release]]:
    """Each game's releases that work on this version of Archipelago, newest first. Games that
    come with Archipelago have none."""
    hashes = tomllib.loads((folder / "index.lock").read_text(encoding="utf-8"))
    games: dict[str, list[Release]] = {}
    for path in sorted((folder / "index").glob("*.toml")):
        world = tomllib.loads(path.read_text(encoding="utf-8"))
        # A version can be in both: [releases] then has the Archipelago versions it works on
        versions = {v: {**world.get("versions", {}).get(v, {}), **world.get("releases", {}).get(v, {})}
                    for v in {**world.get("versions", {}), **world.get("releases", {})}}
        releases = games.setdefault(world["name"], [])
        for version, source in versions.items():
            if version_key(source.get("min_ap_version", archipelago)) > version_key(archipelago) \
                    or version_key(source.get("max_ap_version", archipelago)) < version_key(archipelago):
                continue
            url = source.get("url") or world.get("default_url", "").replace("{{version}}", version)
            # A few old versions are only in the index's own repository, which no game here needs
            if url and "local" not in source:
                releases.append(Release(path.stem, version, url, hashes.get(path.stem, {}).get(version)))
        releases.sort(key=lambda r: version_key(r.version), reverse=True)
    return games


@dataclass
class Checker:
    stage: Path
    index: dict[str, list[Release]]
    cache: Path
    work: Path
    errors: list[tuple[str, str]] = field(default_factory=list)
    """Each with the file it's about"""

    def error(self, file: str, message: str) -> None:
        self.errors.append((file, message))
        if os.environ.get("GITHUB_ACTIONS"):
            # Shown on the pull request; a line break would end it
            print(f"::error file={file}::" + message.replace("%", "%25").replace("\r", "").replace("\n", "%0A"))
        else:
            print(f"✗ {file}: {message}")

    def user_dir(self, name: str, releases: list[Release]) -> Path:
        """An Archipelago user folder with these apworlds."""
        folder = self.work / name
        (folder / "worlds").mkdir(parents=True)
        for release in releases:
            # Python imports the world by the file's name
            shutil.copyfile(release.download(self.cache), folder / "worlds" / f"{release.apworld}.apworld")
        return folder

    def roll(self, user_dir: Path, meta: dict[Any, Any]) -> list[str]:
        path = user_dir / "check-meta.yaml"
        write_meta(meta, path)
        proc = subprocess.run([str(venv_python(self.stage)), str(ROOT / "scripts" / "roll_meta.py"), str(path)],
                              cwd=self.stage, env=archipelago_env(user_dir), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
        for line in proc.stdout.splitlines():
            if line.startswith(MARKER):
                return json.loads(line[len(MARKER):])
        raise CheckError("Couldn't roll the meta file's options:\n" + (proc.stdout + proc.stderr)[-3000:])

    def check_options(self, meta: dict[Any, Any], limits: dict[str, Any]) -> None:
        """Checks the meta file and the limits against the newest version of each game, then looks
        for the options it doesn't have in older and older ones."""
        meta = {game: section for game, section in meta.items() if isinstance(section, dict) and game is not None}
        missing = {game: {*meta.get(game, {}), *limits.get(game, {})} - {"triggers"} for game in {**meta, **limits}}
        age = 0
        while True:
            # Every game at first; after that, the ones with options still to find and versions left
            games = [g for g in missing if age == 0 or (missing[g] and age < len(self.index.get(g, [])))]
            if not games:
                break
            releases = {g: self.index[g][age] for g in games if self.index.get(g)}
            user_dir = self.user_dir(f"options-{age}", list(releases.values()))
            worlds = list_games(self.stage, user_dir)
            found: dict[str, set[str]] = {}
            for game in games:
                version = f" {releases[game].version}" if game in releases else ""
                if game not in worlds.options:
                    if age == 0:
                        file = "meta.yaml" if game in meta else "limits.yaml"
                        self.error(file, f"{game}{version} didn't load" if version else
                                   f"{game} isn't in Archipelago or the index: is the name right?")
                        missing[game] = set()
                    continue
                found[game] = missing[game] & set(worlds.options[game])
                missing[game] -= found[game]
                if age == 0:
                    print(f"  {game}{version or ' (part of Archipelago)'}")
                elif found[game]:
                    print(f"  {game}: only older versions have {', '.join(sorted(found[game]))}, such as{version}")
            self._check_values(user_dir, worlds, meta, limits, found, triggers=age == 0)
            age += 1
        for game, options in missing.items():
            for option in sorted(options):
                for file, content in (("meta.yaml", meta), ("limits.yaml", limits)):
                    if option in content.get(game, {}):
                        self.error(file, f"{game}: no version has an option called {option}")

    def _check_values(self, user_dir: Path, worlds: StageWorlds, meta: dict[Any, Any], limits: dict[str, Any],
                      found: dict[str, set[str]], triggers: bool) -> None:
        sections = {game: {o: v for o, v in meta.get(game, {}).items()
                           if o in options or (triggers and o == "triggers")} for game, options in found.items()}
        for error in self.roll(user_dir, {"meta_description": "Check", **sections}):
            self.error("meta.yaml", error)
        here = {game: {o: v for o, v in limits[game].items() if o in options}
                for game, options in found.items() if game in limits}
        for warning in fit_limits(here, set(here), worlds.options, worlds.ranges).warnings:
            self.error("limits.yaml", warning)

    def check_patches(self, patches: PatchSet) -> None:
        for game, entries in patches.index.items():
            releases = self.index.get(game, [])
            for patch in entries:
                for made_for in (*patch.versions, *patch.sha256):
                    where = f"{game}: {patch.name}, for {made_for[:12]}"
                    release = next((r for r in releases if made_for in (r.version, r.sha256)), None)
                    if release is None:
                        self.error("patches/patches.yaml", f"{where}: the index doesn't have that version to check")
                        continue
                    user_dir = self.user_dir(f"patch-{len(list(self.work.iterdir()))}", [release])
                    # Only this entry, so a problem with another isn't blamed on it
                    only = PatchSet({game: [patch]}, patches.description, patches.folder)
                    result = apply_patches(only, {game}, {game: f"{release.apworld}.apworld"}, user_dir / "worlds")
                    for warning in result.warnings:
                        self.error(f"patches/{patch.file}", warning)
                    if not result.applied:
                        continue
                    if game in list_games(self.stage, user_dir).options:
                        print(f"  {where}: applies")
                    else:
                        self.error(f"patches/{patch.file}", f"{where}: the patched world doesn't load")


def archipelago_version(stage: Path) -> str:
    match = re.search(r'^__version__ = "([^"]+)"', (stage / "Utils.py").read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        raise CheckError("Couldn't find Archipelago's version in its Utils.py")
    return match.group(1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Checks meta.yaml, limits.yaml and patches/ against the real worlds.")
    parser.add_argument("--cache", type=Path, default=data_dir() / "apworlds", help="where to keep downloaded apworlds")
    args = parser.parse_args()

    config = Config()
    meta = load_meta(ROOT / "meta.yaml")
    limits = load_limits(ROOT / "limits.yaml")
    patches = resolve_patches(ROOT / "patches", False, args.cache, "")
    assert patches is not None
    with Checkout(Path(config.stages_dir), config.repo_url, config.branch) as checkout, \
            tempfile.TemporaryDirectory(prefix="cap-check-") as tmp:
        stage = checkout.update()
        checkout.ensure_env()
        version = archipelago_version(stage.path)
        print(f"Archipelago {version}, {stage.branch} at {stage.commit[:7]}")
        index_dir = Path(tmp) / "index"
        # Without the apworlds it also holds
        run(["git", "clone", "--quiet", "--depth=1", "--filter=blob:none", "--sparse", INDEX_URL, str(index_dir)])
        run(["git", "sparse-checkout", "set", "index"], cwd=index_dir)
        work = Path(tmp) / "work"
        work.mkdir()
        checker = Checker(stage.path, read_index(index_dir, version), args.cache, work)
        print("Meta file and limits:")
        checker.check_options(meta, limits)
        print("Patches:")
        checker.check_patches(patches)
    print(f"{len(checker.errors)} problem(s) found" if checker.errors else "Everything fits")
    return 1 if checker.errors else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except CheckError as e:
        sys.exit(str(e))
