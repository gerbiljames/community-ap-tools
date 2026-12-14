import io
import json
import os
import stat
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


def test_install_apworlds_replaces_last_rooms(tmp_path):
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir()
    src = tmp_path / "src"
    src.mkdir()
    for name in ("a.apworld", "b.apworld", "c.apworld"):
        (src / name).write_text(name)
    (stage_dir / "custom_worlds").mkdir()
    (stage_dir / "custom_worlds" / "users_own.apworld").write_text("kept")

    pipeline.install_apworlds(stage_dir, [src / "a.apworld", src / "b.apworld"])
    pipeline.install_apworlds(stage_dir, [src / "c.apworld"])

    names = sorted(p.name for p in (stage_dir / "custom_worlds").glob("*.apworld"))
    assert names == ["c.apworld", "users_own.apworld"]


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


def test_update_checkout_refuses_non_empty_non_git_dir(tmp_path):
    (tmp_path / "file").write_text("x")
    with pytest.raises(stage.StageError, match="isn't empty"):
        stage.update_checkout(tmp_path, "https://example.invalid/repo.git", "main")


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
    assert config.stage_dir == str(tmp_path / "data" / "archipelago")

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


def test_switching_the_stage_between_branches(repo_with_branches, tmp_path):
    stage_dir = tmp_path / "stage"
    assert stage.current_branch(stage_dir) is None

    stage.update_checkout(stage_dir, str(repo_with_branches), "community-ap")
    assert stage.current_branch(stage_dir) == "community-ap"

    _git("checkout", "-q", "feature/thing", cwd=repo_with_branches)
    (repo_with_branches / "Utils.py").write_text('__version__ = "0.7.0"\n')
    _git("commit", "-q", "-am", "newer", cwd=repo_with_branches)

    info = stage.update_checkout(stage_dir, str(repo_with_branches), "feature/thing")
    assert info.subject == "newer"
    assert stage.current_branch(stage_dir) == "feature/thing"
    assert pipeline.stage_version(stage_dir) == "0.7.0"
