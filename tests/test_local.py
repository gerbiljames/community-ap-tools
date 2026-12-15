import zipfile

import pytest
from click.testing import CliRunner

from community_ap_tools.generate import pipeline, wizard
from community_ap_tools.generate.commands import run_cmd


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return path


def _yamls(tmp_path, name="Room yamls.zip"):
    return _zip(tmp_path / name, {
        "Alice.yaml": "name: Alice\ngame: Jigsaw\n",
        "Bob.yaml": "name: Bob\ngame: Jigsaw\n---\nname: Bob2\ngame:\n  Hades: 1\n  Jigsaw: 1\n  Celeste: 0\n",
        "notes.txt": "not a yaml",
    })


def test_the_lobbys_zips_unpack_as_a_download_would(tmp_path):
    yamls = _yamls(tmp_path)
    apworlds = _zip(tmp_path / "apworlds.zip", {"custom_worlds/jigsaw.apworld": b"x", "README.md": "not one"})

    files = pipeline.unpack_local(yamls, apworlds, tmp_path / "run")

    assert files.yaml_count == 2
    assert sorted(p.name for p in files.players_dir.iterdir()) == ["Alice.yaml", "Bob.yaml"]
    assert [p.name for p in files.apworlds] == ["jigsaw.apworld"]
    assert files.run_dir == tmp_path / "run"


def test_the_same_zips_have_the_same_room_folder(tmp_path):
    yamls = _yamls(tmp_path)
    apworlds = _zip(tmp_path / "apworlds.zip", {"custom_worlds/jigsaw.apworld": b"x"})
    folder = pipeline.local_run_dir(tmp_path / "runs", yamls, apworlds)
    assert folder.parent == tmp_path / "runs"
    assert folder.name.startswith("local-Room-yamls-")
    assert pipeline.local_run_dir(tmp_path / "runs", yamls, apworlds) == folder
    assert pipeline.local_run_dir(tmp_path / "runs", yamls, None) != folder


def test_any_zip_of_apworlds_works(tmp_path):
    apworlds = _zip(tmp_path / "mine.zip", {"some/folder/hades.apworld": b"x"})
    files = pipeline.unpack_local(_yamls(tmp_path), apworlds, tmp_path / "runs")
    assert [p.name for p in files.apworlds] == ["hades.apworld"]


def test_without_apworlds(tmp_path):
    files = pipeline.unpack_local(_yamls(tmp_path), None, tmp_path / "runs")
    assert files.apworlds == []


@pytest.mark.parametrize("make, message", [
    (lambda d: d / "missing.zip", "There's no file"),
    (lambda d: (d / "bad.zip").write_text("not a zip") and d / "bad.zip", "isn't a zip"),
    (lambda d: _zip(d / "empty.zip", {"a.txt": "x"}), "has no YAMLs"),
])
def test_zips_that_cant_be_used(tmp_path, make, message):
    with pytest.raises(pipeline.LocalFilesError, match=message):
        pipeline.unpack_local(make(tmp_path), None, tmp_path / "runs")


def test_counting_games_from_yamls(tmp_path):
    files = pipeline.unpack_local(_yamls(tmp_path), None, tmp_path / "runs")
    (files.players_dir / "broken.yaml").write_text("game: [unclosed\n")
    assert pipeline.yaml_game_counts(files.players_dir) == {"Jigsaw": 2, "?": 1, "Hades or Jigsaw": 1}


@pytest.mark.parametrize("args, message", [
    ([], "Give the room's URL or ID, or --yamls"),
    (["room-id", "--yamls", "{yamls}"], "not both"),
    (["room-id", "--apworlds", "{yamls}"], "--apworlds goes with --yamls"),
])
def test_cap_gen_run_needs_a_room_or_zips(tmp_path, args, message):
    yamls = _yamls(tmp_path)
    result = CliRunner().invoke(run_cmd, [a.format(yamls=yamls) for a in args])
    assert result.exit_code == 2
    assert message in result.output


def test_the_wizard_takes_zips(tmp_path, monkeypatch):
    from community_ap_tools.config import Config

    yamls = _yamls(tmp_path)
    apworlds = _zip(tmp_path / "apworlds.zip", {"custom_worlds/jigsaw.apworld": b"x"})
    answers = ["zips", str(tmp_path / "not-a-zip.yaml"), "", str(yamls), str(apworlds)]
    (tmp_path / "not-a-zip.yaml").write_text("name: x\n")
    monkeypatch.setattr(wizard, "_ask", lambda question: answers.pop(0))

    picked = wizard._pick_room(Config(runs_dir=str(tmp_path / "runs")))

    assert isinstance(picked, wizard.LocalRoom)
    assert answers == []  # the file that isn't a zip was asked for again
    assert picked.view.name == "Room yamls.zip"
    assert picked.view.games == {"Jigsaw": 2, "Hades or Jigsaw": 1}
    assert picked.view.ap_version is None and picked.view.locked is None
    assert [p.name for p in picked.files.apworlds] == ["jigsaw.apworld"]
    # Unpacked into this run's own folder, in the zips' room folder; the refused file left none
    run_dir = picked.files.run_dir
    assert run_dir.parent == pipeline.local_run_dir(tmp_path / "runs", yamls, apworlds) / "generations"
    assert [p.name for p in (tmp_path / "runs").iterdir()] == [run_dir.parent.parent.name]


def test_a_lobby_rooms_view():
    view = wizard.lobby_room_view({"name": "CAP", "ap_version": "0.6.8", "locked": False,
                                   "yamls": [{"game": "Jigsaw"}, {"game": "Jigsaw"}, {"game": "Hades"}]})
    assert view == wizard.RoomView(name="CAP", games={"Jigsaw": 2, "Hades": 1}, yaml_count=3,
                                   ap_version="0.6.8", locked=False)
