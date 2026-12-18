from community_ap_tools.generate.limits import FittedLimits
import io
import json
import os
import stat
import sys
import zipfile

import pytest

from community_ap_tools.config import Config, Credential, Credentials
from community_ap_tools.generate import pipeline, stage


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, content in files.items():
            if name.endswith("/"):
                z.writestr(zipfile.ZipInfo(name), "")
            else:
                z.writestr(name, content)
    return path


def test_extract_yamls_flat_and_safe(tmp_path):
    z = _zip(tmp_path / "yamls.zip", {
        "Alice.yaml": "a",
        "Bob.yaml": "b",
        "../evil.yaml": "x",
        "notes.txt": "n",
    })
    dest = tmp_path / "Players"
    dest.mkdir()
    (dest / "stale.yaml").write_text("from the last run")

    extracted = pipeline._extract_flat(z, dest, ".yaml")

    assert sorted(p.name for p in dest.iterdir()) == ["Alice.yaml", "Bob.yaml", "evil.yaml"]
    assert len(extracted) == 3
    assert not (tmp_path / "evil.yaml").exists()


def test_extract_apworlds_from_custom_worlds(tmp_path):
    z = _zip(tmp_path / "apworlds.zip", {
        "custom_worlds/": "",
        "custom_worlds/hades.apworld": "h",
        "custom_worlds/clique.apworld": "c",
        "other/ignored.apworld": "i",
    })
    extracted = pipeline._extract_flat(z, tmp_path / "apworlds", ".apworld", prefix="custom_worlds/")
    assert [p.name for p in extracted] == ["clique.apworld", "hades.apworld"]


def test_apworlds_go_in_the_runs_own_user_folder(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    for name in ("a.apworld", "b.apworld", "c.apworld"):
        (src / name).write_text(name)
    user_dir = tmp_path / "run" / "archipelago"

    pipeline.install_apworlds(user_dir, [src / "a.apworld", src / "b.apworld"])
    pipeline.install_apworlds(user_dir, [src / "c.apworld"])

    assert sorted(p.name for p in (user_dir / "worlds").iterdir()) == ["c.apworld"]
    # The room's own copy rather than another one
    assert (user_dir / "worlds" / "c.apworld").stat().st_ino == (src / "c.apworld").stat().st_ino


def test_stage_version(tmp_path):
    (tmp_path / "Utils.py").write_text('import os\n__version__ = "0.6.8"\nversion_tuple = 1\n')
    assert pipeline.stage_version(tmp_path) == "0.6.8"
    assert pipeline.stage_version(tmp_path / "missing") is None


def test_summarize_room():
    info = {"yamls": [{"game": "Hades"}, {"game": "A Short Hike"}, {"game": "Hades"}, {"game": None}]}
    assert pipeline.summarize_room(info) == {"Hades": 2, "?": 1, "A Short Hike": 1}


def test_read_chunks_splits_git_progress():
    stream = io.BufferedReader(io.BytesIO(b"Receiving objects:  10% (1/10)\rReceiving objects: 100% (10/10)\ndone\n"))
    assert list(stage._read_chunks(stream)) == [
        "Receiving objects:  10% (1/10)",
        "Receiving objects: 100% (10/10)",
        "done",
    ]


def test_git_progress_parsing():
    seen = []
    on_line = stage._git_progress(lambda what, pct: seen.append((what, pct)))
    on_line("remote: Counting objects:  45% (9/20)")
    on_line("Resolving deltas: 100% (5/5), done.")
    on_line("Cloning into 'x'...")
    assert seen == [("Counting objects", 45.0), ("Resolving deltas", 100.0), ("Cloning into 'x'...", None)]


def test_env_is_current_follows_requirements(tmp_path):
    (tmp_path / "requirements.txt").write_text("pyyaml\n")
    python = stage.venv_python(tmp_path)
    python.parent.mkdir(parents=True)
    python.write_text("")
    assert not stage.env_is_current(tmp_path)

    (tmp_path / ".cap-env.json").write_text(json.dumps({"requirements": stage._requirements_hash(tmp_path)}))
    assert stage.env_is_current(tmp_path)

    (tmp_path / "worlds" / "x").mkdir(parents=True)
    (tmp_path / "worlds" / "x" / "requirements.txt").write_text("something-new\n")
    assert not stage.env_is_current(tmp_path)


def test_credentials_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("CAP_CONFIG_DIR", str(tmp_path))
    creds = Credentials()
    creds.set("lobby.example.com/", Credential(token="t", username="u"))

    assert creds.get("https://lobby.example.com") == Credential(token="t", username="u")
    assert stat.S_IMODE(os.stat(creds.path).st_mode) == 0o600
    assert creds.remove("https://lobby.example.com")
    assert creds.get("https://lobby.example.com") is None


def test_config_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("CAP_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CAP_DATA_DIR", str(tmp_path / "data"))
    config = Config.load()
    assert config.lobby_url is None
    assert config.branch == "community-ap"
    assert config.stages_dir == str(tmp_path / "data" / "stages")

    config.lobby_url = "https://lobby.example.com"
    config.save()
    assert Config.load().lobby_url == "https://lobby.example.com"


def test_output_lines_with_brackets_are_shown_as_they_are(capsys):
    from community_ap_tools import ui

    ui.output_line("[notice] A new release of pip is available: [/] [bold]")
    assert "[notice] A new release of pip is available: [/] [bold]" in capsys.readouterr().out


def _git(*args, cwd):
    import subprocess

    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})


@pytest.fixture
def repo_with_branches(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    (repo / "Utils.py").write_text('__version__ = "0.6.8"\n')
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "first", cwd=repo)
    for branch in ("community-ap", "Zeta", "feature/thing"):
        _git("branch", branch, cwd=repo)
    return repo


def test_list_branches(repo_with_branches):
    assert stage.list_branches(str(repo_with_branches)) == ["community-ap", "feature/thing", "main", "Zeta"]


def test_list_branches_of_missing_repo_fails(tmp_path):
    with pytest.raises(stage.StageError):
        stage.list_branches(str(tmp_path / "nothing-here"))


def test_each_branch_has_its_own_checkout(repo_with_branches, tmp_path):
    stages = tmp_path / "stages"
    with stage.Checkout(stages, str(repo_with_branches), "community-ap") as community:
        first = community.update()
    assert first.path == stage.checkout_dir(stages, str(repo_with_branches), "community-ap")
    assert stage.current_branch(first.path) == "community-ap"

    _git("checkout", "-q", "feature/thing", cwd=repo_with_branches)
    (repo_with_branches / "Utils.py").write_text('__version__ = "0.7.0"\n')
    _git("commit", "-q", "-am", "newer", cwd=repo_with_branches)

    with stage.Checkout(stages, str(repo_with_branches), "feature/thing") as feature:
        info = feature.update()
    assert info.subject == "newer"
    assert info.path != first.path and info.path.parent == first.path.parent
    assert stage.current_branch(info.path) == "feature/thing"
    assert pipeline.stage_version(info.path) == "0.7.0"
    # The other branch's checkout is as it was, and the history was fetched once, beside them
    assert pipeline.stage_version(first.path) == "0.6.8"
    assert stage.current_repo(info.path) == str(repo_with_branches)
    assert sorted(p.name for p in first.path.parent.iterdir() if p.is_dir()) == [
        ".repo.git", first.path.name, info.path.name]


def test_a_checkout_left_half_made_is_made_again(repo_with_branches, tmp_path):
    stages = tmp_path / "stages"
    leftover = stage.checkout_dir(stages, str(repo_with_branches), "main")
    leftover.mkdir(parents=True)
    (leftover / "stray").write_text("x")
    with stage.Checkout(stages, str(repo_with_branches), "main") as checkout:
        info = checkout.update()
    assert info.subject == "first"
    assert not (leftover / "stray").exists()


@pytest.mark.parametrize("branch", ["main", "feature/thing", "feature__thing", "Zeta", "x" * 100])
def test_checkout_folders_are_safe_and_apart(branch, tmp_path):
    folder = stage.checkout_dir(tmp_path, "https://github.com/someone/Archipelago.git", branch)
    assert folder.parent.name == "someone__Archipelago"
    assert "/" not in folder.name and not folder.name.startswith(".") and len(folder.name) < 80
    if branch in ("main", "Zeta"):
        assert folder.name == branch
    others = {"feature/thing", "feature__thing"} - {branch}
    assert all(stage.checkout_dir(tmp_path, "https://github.com/someone/Archipelago.git", o) != folder
               for o in others)


def _apworld(path, folder, manifest):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"{folder}/__init__.py", "")
        if manifest is not None:
            z.writestr(f"{folder}/archipelago.json", json.dumps(manifest))
    return path


def test_room_games(tmp_path):
    players = tmp_path / "Players"
    players.mkdir()
    (players / "a.yaml").write_text("name: A\ngame: Hollow Knight\n")
    (players / "b.yaml").write_text("name: B\ngame:\n  Hades: 1\n  TUNIC: 2\n  Celeste 64: 0\n")
    (players / "c.yaml").write_text("name: C\ngame: A Short Hike\n---\nname: D\ngame: Factorio\n")
    (players / "meta.yaml").write_text("meta_description: x\ngame: Not A Player\n")
    (players / "broken.yaml").write_text("name: [unclosed\n")
    assert pipeline.room_games(players) == {"Hollow Knight", "Hades", "TUNIC", "A Short Hike", "Factorio"}


def test_apworld_games(tmp_path):
    def games(name, files):
        path = tmp_path / f"{name}.apworld"
        with zipfile.ZipFile(path, "w") as z:
            for member, text in files.items():
                z.writestr(f"{name}/{member}", text)
        return pipeline.apworld_games(path)

    assert games("hades", {"archipelago.json": json.dumps({"game": "Hades"})}) == {"Hades"}
    assert games("manual_x", {
        "archipelago.json": json.dumps({"authors": ["me"]}),
        "data/game.json": json.dumps({"game": "AlanWake2", "creator": "Ninjabox"}),
        "Game.py": 'game_name = "Manual_%s_%s"\n    game = "not set"\n',
    }) == {"Manual_AlanWake2_Ninjabox"}
    assert games("old_manual", {"data/game.json": json.dumps({"game": "Old", "player": "Someone"})}) == {"Manual_Old_Someone"}
    assert games("crab", {
        "__init__.py": 'class CrabWorld(World):\n    game = "Another Crab\'s Treasure"  # name\n',
        "Items.py": "class CrabItem(Item):\n    game: str = 'Another Crabs Treasure'\n",
        "sub/ignored.py": '    game = "Not Top Level"\n',
    }) == {"Another Crab's Treasure", "Another Crabs Treasure"}
    assert games("computed", {"__init__.py": "class W(World):\n    game = NAME\n"}) is None
    (tmp_path / "bad.apworld").write_text("not a zip")
    assert pipeline.apworld_games(tmp_path / "bad.apworld") is None


def test_select_apworlds_keeps_the_rooms_games_and_unknowns(tmp_path):
    hades = _apworld(tmp_path / "hades.apworld", "hades", {"game": "Hades"})
    tunic = _apworld(tmp_path / "tunic.apworld", "tunic", {"game": "TUNIC"})
    old = _apworld(tmp_path / "old.apworld", "old", None)
    others = [_apworld(tmp_path / f"w{i}.apworld", f"w{i}", {"game": f"Game {i}"}) for i in range(5)]

    selection = pipeline.select_apworlds([hades, tunic, old, *others], {"Hades", "Hollow Knight"})

    assert selection.used == [hades]
    assert selection.unknown == [old]
    assert selection.skipped == [tunic, *others]
    assert selection.installed == [hades, old]
    assert "1 apworld(s)" in pipeline.describe_apworlds(selection)

    selection.installed_all = True
    assert len(selection.installed) == 8
    assert "all 8" in pipeline.describe_apworlds(selection)


def test_prepare_generation_installs_everything_when_a_game_is_missed(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir(parents=True)
    players = tmp_path / "Players"
    players.mkdir()
    (players / "a.yaml").write_text("name: A\ngame: Hidden Game\n")
    # Says it's for another game, but really holds Hidden Game
    hidden = _apworld(tmp_path / "hidden.apworld", "hidden", {"game": "Wrong Name"})
    files = pipeline.RoomFiles(run_dir=tmp_path, players_dir=players, apworlds=[hidden], yaml_count=1)

    def fake_list_games(stage_path, user_dir=None):
        installed = {p.name for p in (user_dir / "worlds").iterdir()}
        return pipeline.StageWorlds({"Hidden Game": []} if "hidden.apworld" in installed else {})

    monkeypatch.setattr(pipeline, "list_games", fake_list_games)
    monkeypatch.setattr(pipeline, "prepare_meta", lambda meta, games, players_dir: None)
    import community_ap_tools.generate.parallel as parallel
    monkeypatch.setattr(parallel, "ensure_host_yaml", lambda stage_path, user_dir=None: None)

    prepared = pipeline.prepare_generation(stage, files, None, None)

    assert prepared.apworlds.installed_all
    assert prepared.missing_games == set()
    assert (files.user_dir / "worlds" / "hidden.apworld").exists()


def test_broken_apworlds_are_left_out(tmp_path):
    good = _apworld(tmp_path / "hades.apworld", "hades", {"game": "Hades"})
    broken = tmp_path / "broken.apworld"
    broken.write_bytes(b"PK\x03\x04 this is not really a zip")
    prepared = pipeline.Preparation(meta=None, apworlds=pipeline.select_apworlds([good, broken], {"Hades"}),
                                    limits=FittedLimits(), limits_path=None,
                                    games={"Hades"}, missing_games=set())
    assert prepared.apworlds.installed == [good]
    assert prepared.apworlds.broken == [broken]
    [warning] = pipeline.preparation_warnings(prepared)
    assert "broken.apworld" in warning


def test_extract_renames_names_that_differ_only_in_case_and_skips_drive_names(tmp_path):
    zip_path = tmp_path / "yamls.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("Player.yaml", "name: A\n")
        z.writestr("player.yaml", "name: B\n")
        z.writestr("C:evil.yaml", "name: C\n")
    names = sorted(p.name for p in pipeline._extract_flat(zip_path, tmp_path / "out", ".yaml"))
    assert names == ["Player.yaml", "player (2).yaml"]


def test_extract_replaces_control_characters_and_keeps_the_player_order(tmp_path):
    zip_path = _zip(tmp_path / "yamls.zip", {"1st.yaml": "a", "\tTabby.yaml": "b", "Alice.yaml": "c"})
    names = [p.name for p in pipeline._extract_flat(zip_path, tmp_path / "out", ".yaml")]
    assert names == [" Tabby.yaml", "1st.yaml", "Alice.yaml"]


def test_requirements_that_didnt_install_stop_the_stage(tmp_path, monkeypatch):
    stage_dir = tmp_path / "stage"
    python = stage.venv_python(stage_dir)
    python.parent.mkdir(parents=True)
    python.touch()
    (stage_dir / "requirements.txt").write_text("something\n")
    commands = []

    def fake_run(cmd, cwd=None, on_line=None):
        commands.append(cmd)
        if cmd[1] == "-c":
            raise stage.StageError("`check` failed with exit code 3:\nRequirement something is not satisfied")
        return []

    monkeypatch.setattr(stage, "run", fake_run)
    with pytest.raises(stage.StageError, match=r"(?s)didn.t all install.*something is not satisfied"):
        stage.ensure_env(stage_dir)
    assert not stage.env_is_current(stage_dir)
    assert [c[1] for c in commands] == ["ModuleUpdate.py", "-c"]


def test_a_venv_without_python_is_recreated(tmp_path, monkeypatch):
    stage_dir = tmp_path / "stage"
    (stage_dir / ".venv").mkdir(parents=True)
    commands = []
    monkeypatch.setattr(stage, "run", lambda cmd, cwd=None, on_line=None: commands.append(cmd) or [])
    stage.ensure_env(stage_dir)
    assert commands[0][:3] == ["uv", "venv", "--clear"]


def test_credentials_survive_a_broken_file(tmp_path):
    creds = Credentials(tmp_path / "credentials.json")
    creds.path.write_text("{ not json")
    assert creds.get("https://lobby.example.com") is None
    creds.set("https://lobby.example.com", Credential(token="t", username="u"))
    assert creds.get("https://lobby.example.com").token == "t"
    assert stat.S_IMODE(os.stat(creds.path).st_mode) == 0o600

    creds.path.write_text(json.dumps({"https://lobby.example.com": {"username": "no token"}}))
    assert creds.get("https://lobby.example.com") is None


def test_one_lobby_has_one_login_however_its_url_is_written(tmp_path):
    creds = Credentials(tmp_path / "credentials.json")
    creds.set("HTTPS://Lobby.Example.com:443/room/x", Credential(token="t", username="u"))
    assert creds.get("https://lobby.example.com").token == "t"
    assert creds.get("https://user@lobby.example.com/").token == "t"


def test_the_meta_file_keeps_only_the_rooms_games(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir(parents=True)
    players = tmp_path / "Players"
    players.mkdir()
    (players / "a.yaml").write_text("name: A\ngame: Hades\n")
    meta = tmp_path / "meta.yaml"
    meta.write_text("meta_description: test\nHades:\n  fatesanity: false\nJigsaw:\n  percentage_fillers_itempool: 0\n")
    files = pipeline.RoomFiles(run_dir=tmp_path, players_dir=players, apworlds=[], yaml_count=1)
    # Jigsaw is installed in the stage, but nobody in the room plays it
    monkeypatch.setattr(pipeline, "list_games", lambda stage_path, user_dir=None: pipeline.StageWorlds(
        {"Hades": ["fatesanity"], "Jigsaw": ["percentage_fillers_itempool"]}))
    import community_ap_tools.generate.parallel as parallel
    monkeypatch.setattr(parallel, "ensure_host_yaml", lambda stage_path, user_dir=None: None)

    pipeline.prepare_generation(stage, files, meta, None)

    import yaml
    assert yaml.safe_load((players / "meta.yaml").read_text()) == {
        "meta_description": "test", "Hades": {"fatesanity": False},
    }


def test_a_manual_world_counts_both_names(tmp_path):
    # The manual's archipelago.json names the game differently from the one it registers
    path = _apworld(tmp_path / "manual_umamusume.apworld", "manual_umamusume", {"game": "Pretty Derby"})
    with zipfile.ZipFile(path, "a") as z:
        z.writestr("manual_umamusume/data/game.json",
                   json.dumps({"game": "UmamusumePrettyDerby", "creator": "Quindo"}))
    assert pipeline.apworld_games(path) == {"Pretty Derby", "Manual_UmamusumePrettyDerby_Quindo"}
    selection = pipeline.select_apworlds([path], {"Manual_UmamusumePrettyDerby_Quindo"})
    assert selection.used == [path]


def _missed_room(tmp_path, monkeypatch, needs_other=False):
    """A room whose one game is in an apworld that names another game, among others it doesn't
    need. With `needs_other`, that apworld only loads alongside another one."""
    stage = tmp_path / "stage"
    stage.mkdir(parents=True)
    players = tmp_path / "Players"
    players.mkdir()
    (players / "a.yaml").write_text("name: A\ngame: Hidden Game\n")
    hidden = _apworld(tmp_path / "hidden.apworld", "hidden", {"game": "Wrong Name"})
    others = [_apworld(tmp_path / f"w{i}.apworld", f"w{i}", {"game": f"Game {i}"}) for i in range(3)]
    files = pipeline.RoomFiles(run_dir=tmp_path, players_dir=players, apworlds=[hidden, *others], yaml_count=1)
    loads = []

    def fake_list_games(stage_path, user_dir=None):
        installed = {p.name for p in (user_dir / "worlds").glob("*.apworld")}
        loads.append(sorted(installed))
        options, sources = {}, {}
        if "hidden.apworld" in installed and (not needs_other or "w0.apworld" in installed):
            options["Hidden Game"], sources["Hidden Game"] = [], "hidden.apworld"
        for i in range(3):
            if f"w{i}.apworld" in installed:
                options[f"Game {i}"], sources[f"Game {i}"] = [], f"w{i}.apworld"
        options["Built In"], sources["Built In"] = [], None
        return pipeline.StageWorlds(options, {}, sources)

    monkeypatch.setattr(pipeline, "list_games", fake_list_games)
    monkeypatch.setattr(pipeline, "prepare_meta", lambda meta, games, players_dir: None)
    import community_ap_tools.generate.parallel as parallel
    monkeypatch.setattr(parallel, "ensure_host_yaml", lambda stage_path, user_dir=None: None)
    return stage, files, loads


def test_a_missed_apworld_is_found_and_only_it_is_kept(tmp_path, monkeypatch):
    stage, files, loads = _missed_room(tmp_path, monkeypatch)

    prepared = pipeline.prepare_generation(stage, files, None, None)

    assert prepared.missing_games == set()
    assert not prepared.apworlds.installed_all
    assert [a.name for a in prepared.apworlds.found_by_loading] == ["hidden.apworld"]
    assert sorted(p.name for p in (files.user_dir / "worlds").glob("*.apworld")) == ["hidden.apworld"]
    assert len(loads[1]) == 4  # every apworld loaded once, to find it
    described = pipeline.describe_apworlds(prepared.apworlds)
    assert "found by loading every apworld: hidden" in described
    assert "(3 others not needed)" in described


def test_every_apworld_is_kept_if_the_found_one_needs_another(tmp_path, monkeypatch):
    stage, files, loads = _missed_room(tmp_path, monkeypatch, needs_other=True)

    prepared = pipeline.prepare_generation(stage, files, None, None)

    assert prepared.missing_games == set()
    assert prepared.apworlds.installed_all
    assert len(list((files.user_dir / "worlds").glob("*.apworld"))) == 4


class _Lobby:
    """Stands in for LobbyClient, with a room whose used and whole sets of apworlds are these."""

    def __init__(self, used, everything):
        self._used, self._all = used, everything
        self.downloads = []

    def _apworlds(self, kind, dest, apworlds):
        self.downloads.append(kind)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return _zip(dest, {f"custom_worlds/{a.name}": a.read_bytes() for a in apworlds})

    def download_yamls(self, room_id, dest, progress=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        return _zip(dest, {"a.yaml": "name: A\ngame: Hidden Game\n"})

    def download_used_apworlds(self, room_id, dest, progress=None):
        return self._apworlds("used", dest, self._used)

    def download_all_apworlds(self, room_id, dest, progress=None):
        return self._apworlds("all", dest, self._all)


def test_only_the_used_apworlds_are_downloaded_when_they_are_enough(tmp_path, monkeypatch):
    stage, room, loads = _missed_room(tmp_path, monkeypatch)
    lobby = _Lobby(used=room.apworlds[:1], everything=room.apworlds)
    files = pipeline.fetch_room(lobby, "room", tmp_path / "run")
    asked = []

    prepared = pipeline.prepare_generation(stage, files, None, None, on_fetch_all=asked.append)

    assert prepared.missing_games == set()
    assert lobby.downloads == ["used"]
    assert asked == []


@pytest.mark.parametrize("used, needs_other, installed", [
    # The lobby's index names the game differently, so it isn't among the used ones
    (slice(0, 0), False, ["hidden.apworld"]),
    # The game's apworld only loads alongside one that no YAML uses
    (slice(0, 1), True, ["hidden.apworld", "w0.apworld", "w1.apworld", "w2.apworld"]),
])
def test_every_apworld_is_downloaded_when_a_game_has_no_world(tmp_path, monkeypatch, used, needs_other, installed):
    stage, room, loads = _missed_room(tmp_path, monkeypatch, needs_other=needs_other)
    lobby = _Lobby(used=room.apworlds[used], everything=room.apworlds)
    files = pipeline.fetch_room(lobby, "room", tmp_path / "run")
    asked = []

    prepared = pipeline.prepare_generation(stage, files, None, None, on_fetch_all=asked.append)

    assert prepared.missing_games == set()
    assert lobby.downloads == ["used", "all"]
    assert asked == [{"Hidden Game"}]
    assert sorted(p.name for p in (files.user_dir / "worlds").glob("*.apworld")) == installed


def test_a_game_in_none_of_the_rooms_apworlds_is_looked_for_once(tmp_path, monkeypatch):
    stage, room, loads = _missed_room(tmp_path, monkeypatch)
    lobby = _Lobby(used=[], everything=room.apworlds[1:])
    files = pipeline.fetch_room(lobby, "room", tmp_path / "run")

    prepared = pipeline.prepare_generation(stage, files, None, None)

    assert prepared.missing_games == {"Hidden Game"}
    assert lobby.downloads == ["used", "all"]


def test_list_games_reports_options_ranges_and_apworlds(tmp_path):
    """Runs the real list_games script against stand-ins for Archipelago's Options and worlds."""
    stage = tmp_path / "stage"
    (stage / "worlds").mkdir(parents=True)
    (stage / "Options.py").write_text(
        "import abc\n"
        "class Option(metaclass=abc.ABCMeta): pass\n"
        "class Range(Option):\n    range_start = 0\n    range_end = 1\n"
        "class Toggle(Option): pass\n"
    )
    (stage / "worlds" / "__init__.py").write_text(
        "from Options import Range, Toggle\n"
        "class Pieces(Range):\n    range_start = 4\n    range_end = 2000\n"
        "class Hints:\n    type_hints = {'number_of_pieces': Pieces, 'rotation': Toggle}\n"
        "class Jigsaw:\n    options_dataclass = Hints\n    zip_path = '/stage/custom_worlds/jigsaw.apworld'\n"
        "class BuiltIn:\n    options_dataclass = Hints\n    zip_path = None\n"
        "class AutoWorldRegister:\n    world_types = {'Jigsaw': Jigsaw, 'Built In': BuiltIn}\n"
    )
    venv = stage / ".venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(sys.executable)

    worlds = pipeline.list_games(stage)

    assert worlds.options == {"Jigsaw": ["number_of_pieces", "rotation"], "Built In": ["number_of_pieces", "rotation"]}
    assert worlds.ranges["Jigsaw"] == {"number_of_pieces": (4, 2000)}
    assert worlds.sources == {"Jigsaw": "jigsaw.apworld", "Built In": None}
