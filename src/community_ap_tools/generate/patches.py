"""Patches the community keeps for apworlds, in patches/ of the community-ap-tools repository.

patches.yaml lists each game's patches and the versions they're for; each is a unified diff beside
it. `cap` downloads them as it does the meta file, and applies them to the run's own copy of the
apworlds. A patch that can't be applied never stops a run: the world generates as it is, with a
warning.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
import yaml

from .community import CommunityFileError, Source, download

INDEX = "patches.yaml"
_PATCH_KEYS = {"name", "versions", "sha256", "file", "source"}


class PatchError(Exception):
    """A patch can't be applied to an apworld."""


@dataclass(frozen=True)
class Patch:
    game: str
    name: str
    """What it does, as shown to the user. Entries of a game with one name are the same patch for
    different versions."""
    file: str
    versions: tuple[str, ...] = ()
    sha256: tuple[str, ...] = ()
    source: str | None = None

    @property
    def made_for(self) -> list[str]:
        return [*self.versions, *(f"the file with sha256 {h[:7]}" for h in self.sha256)]


PatchIndex = dict[str, list[Patch]]


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f'{where} should be a list of strings, in quotes, such as ["1.0"].')
    return tuple(value)


def parse_index(text: str, name: str) -> PatchIndex:
    """The patches listed in `text`. Raises ValueError unless it's a valid patches.yaml."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"{name} isn't valid YAML: {e}") from e
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{name} isn't a list of patches: it should map games to their patches.")
    index: PatchIndex = {}
    for game, entries in raw.items():
        if not isinstance(game, str) or not isinstance(entries, list) or not entries:
            raise ValueError(f"{name}: {game!r} should have a list of patches.")
        for n, entry in enumerate(entries, 1):
            where = f"{name}: {game}: patch {n}"
            if not isinstance(entry, dict):
                raise ValueError(f"{where} should have a `name`, a `file` and `versions`.")
            unknown = set(entry) - _PATCH_KEYS
            if unknown:
                raise ValueError(f"{where} has {', '.join(map(str, sorted(unknown, key=str)))}, which isn't understood.")
            for key in ("name", "file"):
                if not isinstance(entry.get(key), str) or not entry[key]:
                    raise ValueError(f"{where} should have a `{key}`.")
            # The file is saved under this name, so it can't name a folder
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.patch", entry["file"]):
                raise ValueError(f"{where}: `file` should be a plain file name ending in .patch.")
            source = entry.get("source")
            if source is not None and not isinstance(source, str):
                raise ValueError(f"{where}: `source` should be text.")
            patch = Patch(game=game, name=entry["name"], file=entry["file"], source=source,
                          versions=_strings(entry.get("versions"), f"{where}: versions"),
                          sha256=tuple(h.lower() for h in _strings(entry.get("sha256"), f"{where}: sha256")))
            if not patch.versions and not patch.sha256:
                raise ValueError(f"{where} should have `versions` or `sha256`, to say what it's for.")
            index.setdefault(game, []).append(patch)
    return index


def _check_diff(text: str, name: str) -> None:
    if not re.search(r"^--- .+\r?\n\+\+\+ .+\r?\n@@ ", text, re.MULTILINE):
        raise ValueError(f"{name} isn't a unified diff.")


@dataclass
class PatchSet:
    """The patches a run can use, and where their diffs come from."""

    index: PatchIndex
    description: str
    folder: Path
    """The folder with the diffs: the user's own, or the one for downloads"""
    url: str | None = None
    """Where the diffs are downloaded from, or None for the user's own"""
    warning: str | None = None
    transport: httpx.BaseTransport | None = None

    def fetch(self, patch: Patch) -> Source:
        """The patch's diff. Raises CommunityFileError if there's no way to get it."""
        if self.url is not None:
            return download(self.folder, patch.file, self.url + patch.file, _check_diff, patch.file, None,
                            self.transport)
        path = self.folder / patch.file
        try:
            _check_diff(path.read_text(encoding="utf-8"), str(path))
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise CommunityFileError(str(e)) from e
        return Source(path, str(path))


def resolve_patches(patches_dir: Path | None, no_patches: bool, cache_dir: Path, url: str,
                    transport: httpx.BaseTransport | None = None) -> PatchSet | None:
    """The patches to use: the ones in `patches_dir` if given, none with `no_patches`, otherwise
    the community's, from the folder at `url`. Failing to download them is only a warning."""
    if no_patches:
        return None
    if patches_dir is not None:
        path = patches_dir / INDEX
        try:
            index = parse_index(path.read_text(encoding="utf-8-sig"), str(path))
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise CommunityFileError(str(e)) from e
        return PatchSet(index, str(path), patches_dir)
    folder = cache_dir / "patches"
    try:
        source = download(folder, INDEX, url + INDEX, parse_index, f"Community AP {INDEX}", None, transport)
    except CommunityFileError as e:
        return PatchSet({}, "none, as they couldn't be downloaded", folder, url,
                        warning=f"{e} Worlds generate without the community's patches.")
    index = parse_index(source.path.read_text(encoding="utf-8-sig"), str(source.path))
    return PatchSet(index, source.description, folder, url, source.warning, transport)


@dataclass
class AppliedPatch:
    game: str
    name: str
    version: str | None
    """The apworld's world_version"""
    apworld: str
    patch_sha256: str
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def describe(self) -> str:
        version = f" {self.version}" if self.version else ""
        return f"Patched {self.game}{version}: {self.name}" + (f" ({self.source})" if self.source else "")


@dataclass
class PatchResult:
    applied: list[AppliedPatch] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def world_version(apworld: Path) -> str | None:
    """The world_version in the apworld's archipelago.json, or None if it doesn't have one."""
    try:
        with zipfile.ZipFile(apworld) as z:
            for member in z.namelist():
                if member.count("/") == 1 and member.endswith("/archipelago.json"):
                    manifest = json.loads(z.read(member).decode("utf-8-sig"))
                    version = manifest.get("world_version") if isinstance(manifest, dict) else None
                    return str(version) if version else None
    except (OSError, ValueError, zipfile.BadZipFile):
        pass
    return None


def apply_patches(patches: PatchSet, games: set[str], sources: dict[str, str | None], worlds_dir: Path) -> PatchResult:
    """Applies the patches for `games` to the apworlds in `worlds_dir`. `sources` has the apworld
    each game loads from, or None for a world that's part of Archipelago."""
    result = PatchResult()
    for game in sorted(games & set(patches.index)):
        if game not in sources:
            continue  # No world for it at all, which has its own warning
        named: dict[str, list[Patch]] = {}
        for patch in patches.index[game]:
            named.setdefault(patch.name, []).append(patch)
        file_name = sources[game]
        if file_name is None:
            result.warnings.extend(
                f"There's a patch for {game} ({name}), but this branch of Archipelago has its own {game} and "
                "patches are only for apworlds, so it's generating without it." for name in named)
            continue
        apworld = worlds_dir / file_name
        version = world_version(apworld)
        # Before any patch changes the file
        digest = hashlib.sha256(apworld.read_bytes()).hexdigest()
        for name, candidates in named.items():
            patch = next((p for p in candidates if version in p.versions or digest in p.sha256), None)
            if patch is None:
                made_for = ", ".join(v for p in candidates for v in p.made_for)
                here = version or f"one without a version (sha256 {digest[:7]})"
                result.warnings.append(f"There's a patch for {game} ({name}), but it's for {made_for} and this room "
                                       f"has {here}, so it's generating without it.")
                continue
            try:
                diff = patches.fetch(patch)
                if diff.warning:
                    result.warnings.append(diff.warning)
                _apply(apworld, diff.path.read_bytes())
            except (CommunityFileError, PatchError, OSError, zipfile.BadZipFile) as e:
                result.warnings.append(f"Couldn't apply the patch for {game} ({name}), so it's generating without it: {e}")
                continue
            result.applied.append(AppliedPatch(
                game=game, name=name, version=version, apworld=file_name, source=patch.source,
                patch_sha256=hashlib.sha256(diff.path.read_bytes()).hexdigest()))
    return result


def _git_apply(folder: Path, *args: str) -> bytes:
    """Runs `git apply` on diff.patch beside `folder`, as plain files: no repository around it, and
    none of the user's git settings."""
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(folder.parent), "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"}
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(name, None)
    proc = subprocess.run(["git", "apply", "--whitespace=nowarn", *args, str(folder.parent / "diff.patch")],
                          cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True)
    if proc.returncode != 0:
        reason = proc.stderr.decode(errors="replace").strip().splitlines()
        raise PatchError(reason[0].removeprefix("error: ") if reason else "git apply failed")
    return proc.stdout


def _lf(content: bytes) -> bytes:
    return content.replace(b"\r\n", b"\n")


def _apply(apworld: Path, diff: bytes) -> None:
    """Applies the diff to the apworld, replacing the file. Raises PatchError, with the apworld as it
    was, if any of it doesn't fit."""
    diff = _lf(diff)
    if b"\nGIT binary patch\n" in diff:
        raise PatchError("it changes a binary file, which patches can't")
    # A diff from a world's own repository has worlds/ before the paths an apworld has
    paths = re.findall(rb"^(?:---|\+\+\+) [ab]/(\S+)", diff, re.MULTILINE)
    strip = "-p2" if paths and all(p.startswith(b"worlds/") for p in paths) else "-p1"
    with tempfile.TemporaryDirectory(prefix="cap-patch-") as tmp, zipfile.ZipFile(apworld) as z:
        folder = Path(tmp) / "apworld"
        folder.mkdir()
        (Path(tmp) / "diff.patch").write_bytes(diff)
        touched = []
        for line in _git_apply(folder, "--numstat", "-z", strip).split(b"\0"):
            if not line:
                continue
            name = line.split(b"\t", 2)[-1].decode()
            parts = PurePosixPath(name).parts
            if not name or len(line.split(b"\t", 2)) != 3 or ".." in parts or name.startswith("/") or "\\" in name \
                    or ":" in name:
                raise PatchError(f"it has a path patches can't use: {name!r}")
            touched.append(name)
        members = set(z.namelist())
        for name in touched:
            if name in members:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                # Diffs have LF line endings, whichever the apworld was packed with
                target.write_bytes(_lf(z.read(name)))
        _git_apply(folder, strip)

        changed: dict[str, bytes | None] = {}
        for name in touched:
            path = folder / name
            changed[name] = content = path.read_bytes() if path.is_file() else None
            if content is not None and name.endswith(".py"):
                try:
                    compile(content, name, "exec", dont_inherit=True)
                except (SyntaxError, ValueError) as e:
                    raise PatchError(f"{name} isn't valid Python once patched: {e}") from e
    _rewrite(apworld, changed)


def _rewrite(apworld: Path, changed: dict[str, bytes | None]) -> None:
    """Replaces the apworld with one with the `changed` files, None for a deleted one. It's a new
    file rather than the same one edited: the old one is also the room's own copy."""
    # Compiled copies of changed files, which Python could load instead of them
    stale = {name + "c" for name in changed if name.endswith(".py")}
    fd, tmp = tempfile.mkstemp(dir=apworld.parent, prefix=f".{apworld.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f, zipfile.ZipFile(apworld) as z, \
                zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as out:
            for info in z.infolist():
                if info.filename not in changed and info.filename not in stale:
                    out.writestr(info, z.read(info))
            for name, content in changed.items():
                if content is not None:
                    out.writestr(name, content)
        shutil.copymode(apworld, tmp)
        # Windows refuses this while the apworld is open
        os.replace(tmp, apworld)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
