import hashlib
import json
import zipfile
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from community_ap_tools.generate import commands, patches, pipeline
from community_ap_tools.generate.community import CommunityFileError
from community_ap_tools.generate.patches import apply_patches, parse_index, resolve_patches

REPO = Path(__file__).parent.parent
CODE = "def hints():\n    slow()\n    return 1\n"
PATCHED = CODE.replace("slow()", "fast()")
DIFF = """diff --git a/worlds/game/hints.py b/worlds/game/hints.py
--- a/worlds/game/hints.py
+++ b/worlds/game/hints.py
@@ -1,3 +1,3 @@
 def hints():
-    slow()
+    fast()
     return 1
"""
INDEX = """
Some Game:
  - name: faster hints
    versions: ["1.0"]
    file: game.patch
    source: https://example.com/pull/1
"""
URL = "https://example.com/patches/"


def _apworld(path, version="1.0", code=CODE, **files):
    manifest = {"game": "Some Game", **({"world_version": version} if version else {})}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("game/archipelago.json", json.dumps(manifest))
        z.writestr("game/hints.py", code)
        z.writestr("game/data.bin", b"\x00\r\n\x01")
        for name, content in files.items():
            z.writestr(f"game/{name}", content)
    return path


def _read(apworld, name="game/hints.py"):
    with zipfile.ZipFile(apworld) as z:
        return z.read(name).decode()


@pytest.fixture
def room(tmp_path):
    """The room's apworld, installed in a run's folder as a run does, and a folder of patches."""
    class Room:
        folder = tmp_path / "patches"
        original = tmp_path / "room" / "game.apworld"
        worlds = tmp_path / "user" / "worlds"
        installed = worlds / "game.apworld"

        def make(self, **kwargs):
            _apworld(self.original, **kwargs)
            pipeline.install_apworlds(tmp_path / "user", [self.original])

        def write(self, index=INDEX, **diffs):
            self.folder.mkdir(exist_ok=True)
            (self.folder / "patches.yaml").write_text(index)
            for name, diff in (diffs or {"game": DIFF}).items():
                (self.folder / f"{name}.patch").write_text(diff)

        def apply(self, games=("Some Game",), sources=None):
            found = resolve_patches(self.folder, False, tmp_path / "cache", URL)
            return apply_patches(found, set(games), sources or {"Some Game": "game.apworld"}, self.worlds)

    (tmp_path / "room").mkdir()
    made = Room()
    made.make()
    made.write()
    return made


def test_the_repositorys_patches_are_valid():
    found = resolve_patches(REPO / "patches", False, Path("unused"), URL)
    listed = [patch for entries in found.index.values() for patch in entries]
    for patch in listed:
        found.fetch(patch)
    # Each diff is listed: one left out would never be applied
    assert {p.file for p in listed} == {p.name for p in (REPO / "patches").glob("*.patch")}


@pytest.mark.parametrize("code", [CODE, CODE.replace("\n", "\r\n")])
def test_a_patch_for_this_version_is_applied(room, code):
    room.make(code=code, **{"hints.pyc": "compiled from the old code"})
    result = room.apply()
    assert result.warnings == []
    [applied] = result.applied
    assert applied.describe() == "Patched Some Game 1.0: faster hints (https://example.com/pull/1)"
    assert applied.to_dict()["patch_sha256"] == hashlib.sha256(DIFF.encode()).hexdigest()
    assert _read(room.installed) == PATCHED
    with zipfile.ZipFile(room.installed) as z:
        assert sorted(z.namelist()) == ["game/archipelago.json", "game/data.bin", "game/hints.py"]
        assert z.read("game/data.bin") == b"\x00\r\n\x01"
    # The room's own copy was the same file on disk until it was patched
    assert _read(room.original) == code
    assert [p.name for p in room.worlds.iterdir()] == ["game.apworld"]


def test_the_apworld_is_closed_before_its_replaced(room, monkeypatch):
    opened = []
    replace = patches.os.replace

    class TrackedZipFile(zipfile.ZipFile):
        def __init__(self, file, *args, **kwargs):
            super().__init__(file, *args, **kwargs)
            opened.append(self)

    def windows_replace(src, dst):
        if any(z.fp is not None and z.filename == str(dst) for z in opened):
            raise PermissionError(13, "Access is denied", str(dst))
        replace(src, dst)

    monkeypatch.setattr(patches.zipfile, "ZipFile", TrackedZipFile)
    monkeypatch.setattr(patches.os, "replace", windows_replace)
    result = room.apply()
    assert result.warnings == []
    assert _read(room.installed) == PATCHED


def test_a_patch_can_name_the_file_instead_of_a_version(room):
    room.make(version=None)
    digest = hashlib.sha256(room.original.read_bytes()).hexdigest()
    room.write(INDEX.replace('versions: ["1.0"]', f'sha256: ["{digest}"]'))
    assert [a.version for a in room.apply().applied] == [None]
    room.write(INDEX.replace('versions: ["1.0"]', f'sha256: ["{"0" * 64}"]'))
    room.make(version=None, code=CODE + "# another\n")
    [warning] = room.apply().warnings
    assert "it's for the file with sha256 0000000 and this room has one without a version (sha256 " in warning


def test_the_wrong_version_warns_and_leaves_the_world_alone(room):
    room.make(version="1.1")
    result = room.apply()
    assert result.applied == []
    assert result.warnings == ["There's a patch for Some Game (faster hints), but it's for 1.0 and this room has "
                               "1.1, so it's generating without it."]
    assert _read(room.installed) == CODE


def test_another_entry_can_cover_another_version(room):
    second = INDEX.split("Some Game:\n")[1].replace("1.0", "1.1").replace("game.patch", "other.patch")
    room.write(INDEX + second, game="unused", other=DIFF)
    room.make(version="1.1")
    result = room.apply()
    assert len(result.applied) == 1 and result.warnings == []


def test_two_patches_for_one_world_both_apply(room):
    second = INDEX.split("Some Game:\n")[1].replace("faster hints", "new number").replace("game.patch", "two.patch")
    room.write(INDEX + second, game=DIFF, two=DIFF.replace("-    slow()\n+    fast()\n     return 1\n",
                                                           "     fast()\n-    return 1\n+    return 2\n"))
    assert [a.name for a in room.apply().applied] == ["faster hints", "new number"]
    assert _read(room.installed) == PATCHED.replace("return 1", "return 2")


def test_games_nobody_plays_arent_mentioned(room):
    room.make(version="1.1")
    result = room.apply(games=["Other Game"])
    assert result.applied == [] and result.warnings == []


def test_a_world_from_the_branch_isnt_patched(room):
    result = room.apply(sources={"Some Game": None})
    assert result.applied == []
    assert "this branch of Archipelago has its own Some Game" in result.warnings[0]


@pytest.mark.parametrize("diff, reason", [
    (DIFF.replace("slow()", "other()"), "patch failed: game/hints.py:1"),
    (DIFF.replace("fast()", "fast("), "isn't valid Python once patched"),
    (DIFF.replace("worlds/game/", "game/../../"), "../"),
    (DIFF.replace("worlds/game/hints.py", "worlds/game/missing.py"), "missing.py"),
    ("just text\n", "isn't a unified diff"),
])
def test_a_patch_that_doesnt_fit_warns_and_leaves_the_world_alone(room, diff, reason):
    before = room.installed.read_bytes()
    room.write(game=diff)
    result = room.apply()
    assert result.applied == []
    [warning] = result.warnings
    assert warning.startswith("Couldn't apply the patch for Some Game (faster hints), so it's generating without it")
    assert reason in warning
    assert room.installed.read_bytes() == before


def test_patches_can_add_and_delete_files(room):
    room.make(**{"old.py": "x = 1\n"})
    room.write(game=DIFF + "diff --git a/worlds/game/new.py b/worlds/game/new.py\nnew file mode 100644\n"
                           "--- /dev/null\n+++ b/worlds/game/new.py\n@@ -0,0 +1 @@\n+y = 2\n"
                           "diff --git a/worlds/game/old.py b/worlds/game/old.py\ndeleted file mode 100644\n"
                           "--- a/worlds/game/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x = 1\n")
    result = room.apply()
    assert result.warnings == []
    assert _read(room.installed, "game/new.py") == "y = 2\n"
    with zipfile.ZipFile(room.installed) as z:
        assert "game/old.py" not in z.namelist()


@pytest.mark.parametrize("text, message", [
    (INDEX.replace('["1.0"]', "[1.0]"), "in quotes"),
    (INDEX.replace("game.patch", "../game.patch"), "plain file name"),
    (INDEX.replace('    versions: ["1.0"]\n', ""), "to say what it's for"),
    (INDEX.replace("source:", "sauce:"), "sauce"),
    ("- a list\n", "should map games"),
])
def test_an_index_with_a_mistake_is_refused(text, message):
    with pytest.raises(ValueError, match=message):
        parse_index(text, "patches.yaml")


class _Server:
    def __init__(self, **files):
        self.files = files
        self.asked = []
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request):
        name = request.url.path.rsplit("/", 1)[1]
        self.asked.append(name)
        text = self.files.get(name.replace(".", "_"))
        return httpx.Response(404) if text is None else httpx.Response(200, text=text)


def test_patches_are_downloaded_when_a_room_needs_them(room, tmp_path):
    server = _Server(patches_yaml=INDEX, game_patch=DIFF)
    found = resolve_patches(None, False, tmp_path / "cache", URL, server.transport)
    assert found.description.startswith("Community AP patches.yaml (sha256 ")
    sources = {"Some Game": "game.apworld", "Other": None}
    assert apply_patches(found, {"Other"}, sources, room.worlds).applied == []
    assert server.asked == ["patches.yaml"]
    assert len(apply_patches(found, {"Some Game"}, sources, room.worlds).applied) == 1
    assert server.asked == ["patches.yaml", "game.patch"]

    # Later, with the server down, the saved ones are used, and it says so
    room.make()
    server.files.clear()
    again = resolve_patches(None, False, tmp_path / "cache", URL, server.transport)
    assert "Couldn't check for a newer" in again.warning
    result = apply_patches(again, {"Some Game"}, sources, room.worlds)
    assert len(result.applied) == 1 and "Couldn't check for a newer game.patch" in result.warnings[0]


def test_a_failed_download_only_warns(room, tmp_path):
    found = resolve_patches(None, False, tmp_path / "cache", URL, _Server().transport)
    assert found.index == {}
    assert "Worlds generate without the community's patches" in found.warning
    found = resolve_patches(None, False, tmp_path / "cache", URL, _Server(patches_yaml=INDEX).transport)
    result = apply_patches(found, {"Some Game"}, {"Some Game": "game.apworld"}, room.worlds)
    assert result.applied == [] and "Couldn't download the game.patch" in result.warnings[0]
    assert _read(room.installed) == CODE


def test_a_folder_of_patches_must_be_valid(tmp_path):
    with pytest.raises(CommunityFileError, match="patches.yaml"):
        resolve_patches(tmp_path, False, tmp_path / "cache", URL)


def test_no_patches():
    assert resolve_patches(None, True, Path("unused"), URL) is None


@pytest.mark.parametrize("command", [commands.run_cmd, commands.gen])
def test_patches_and_no_patches_dont_go_together(tmp_path, command):
    args = ["some-room"] if command is commands.run_cmd else []
    result = CliRunner().invoke(command, ["--patches", str(tmp_path), "--no-patches", *args])
    assert result.exit_code == 2
    assert "not both" in result.output


def test_preparing_a_room_patches_its_worlds(room, tmp_path, monkeypatch):
    from community_ap_tools.generate import parallel
    players = tmp_path / "run" / "Players"
    players.mkdir(parents=True)
    (players / "a.yaml").write_text("name: A\ngame: Some Game\n")
    files = pipeline.RoomFiles(run_dir=tmp_path / "run", players_dir=players, apworlds=[room.original], yaml_count=1)
    monkeypatch.setattr(pipeline, "list_games", lambda stage, user_dir=None: pipeline.StageWorlds(
        {"Some Game": []}, {}, {"Some Game": "game.apworld"}))
    monkeypatch.setattr(pipeline, "prepare_meta", lambda meta, games, players_dir: None)
    monkeypatch.setattr(parallel, "ensure_host_yaml", lambda stage, user_dir=None: None)
    found = resolve_patches(room.folder, False, tmp_path / "cache", URL)
    installed = files.user_dir / "worlds" / "game.apworld"

    prepared = pipeline.prepare_generation(tmp_path, files, Path("unused"), None, found)
    assert len(prepared.patches.applied) == 1 and _read(installed) == PATCHED

    room.make(version="1.1")
    prepared = pipeline.prepare_generation(tmp_path, files, Path("unused"), None, found)
    assert any("this room has 1.1" in w for w in pipeline.preparation_warnings(prepared))

    # Turned off: the world as the room has it, and nothing said
    prepared = pipeline.prepare_generation(tmp_path, files, Path("unused"), None, None)
    assert pipeline.preparation_warnings(prepared) == [] and _read(installed) == CODE
