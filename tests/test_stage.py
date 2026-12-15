import pytest


@pytest.mark.parametrize("url, name", [
    ("https://github.com/gerbiljames/Archipelago-Crystal.git", "gerbiljames/Archipelago-Crystal"),
    ("https://github.com/ArchipelagoMW/Archipelago", "ArchipelagoMW/Archipelago"),
    ("https://github.com/ArchipelagoMW/Archipelago/", "ArchipelagoMW/Archipelago"),
    ("git@github.com:gerbiljames/Archipelago-Crystal.git", "gerbiljames/Archipelago-Crystal"),
    ("ssh://git@github.com/gerbiljames/Archipelago-Crystal.git", "gerbiljames/Archipelago-Crystal"),
    ("https://gitlab.com/someone/ap.git", "https://gitlab.com/someone/ap"),
    ("/home/someone/ap/", "/home/someone/ap"),
])
def test_repo_name(url, name):
    from community_ap_tools.generate.stage import repo_name
    assert repo_name(url) == name


def test_describe_branch_names_the_repository():
    from community_ap_tools.config import DEFAULT_REPO_URL
    from community_ap_tools.generate.stage import describe_branch
    assert describe_branch("community-ap", DEFAULT_REPO_URL) == "community-ap from gerbiljames/Archipelago-Crystal"


def _repo(path, branch, text):
    """A local repository with one commit on `branch`, named as its default."""
    import subprocess
    subprocess.run(["git", "init", "-q", "-b", branch, str(path)], check=True)
    (path / "which.txt").write_text(text)
    subprocess.run(["git", "-C", str(path), "add", "which.txt"], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "commit", "-q", "-m", text], check=True)
    return str(path)


def test_default_branch(tmp_path):
    from community_ap_tools.generate.stage import default_branch
    assert default_branch(_repo(tmp_path / "ap", "main", "main AP")) == "main"


def test_the_stage_moves_between_repositories(tmp_path):
    from community_ap_tools.generate.stage import current_branch, current_repo, same_repo, update_checkout
    community = _repo(tmp_path / "community", "community-ap", "community")
    main = _repo(tmp_path / "main", "main", "main AP")
    stage = tmp_path / "stage"

    update_checkout(stage, community, "community-ap")
    assert (stage / "which.txt").read_text() == "community"
    info = update_checkout(stage, main, "main")
    assert (stage / "which.txt").read_text() == "main AP"
    assert current_branch(stage) == "main" and same_repo(current_repo(stage) or "", main)
    assert info.subject == "main AP"
    update_checkout(stage, community, "community-ap")
    assert (stage / "which.txt").read_text() == "community"


def test_the_branch_for_a_run(monkeypatch):
    from community_ap_tools.config import Config
    from community_ap_tools.generate import commands, stage
    monkeypatch.setattr(stage, "default_branch", lambda repo: "main")
    config = Config()
    # Nothing asked for: the saved branch, chosen later
    assert commands._branch_for_run(config, None, None) is None
    # The saved repository, written another way, keeps the saved branch
    assert commands._branch_for_run(config, config.repo_url.removesuffix(".git"), None) is None
    # Another repository: its default branch, unless a branch is asked for
    assert commands._branch_for_run(config, "https://github.com/ArchipelagoMW/Archipelago.git", None) == "main"
    assert commands._branch_for_run(config, "https://github.com/ArchipelagoMW/Archipelago.git", "0.6.8") == "0.6.8"


def test_the_wizard_defaults_to_the_saved_branch(monkeypatch):
    from community_ap_tools.config import Config
    from community_ap_tools.generate import stage, wizard
    monkeypatch.setattr(stage, "default_branch", lambda repo: "main")
    config = Config(branch="my-branch")
    assert wizard._default_branch(config, config.repo_url) == "my-branch"
    assert wizard._default_branch(config, "https://github.com/ArchipelagoMW/Archipelago.git") == "main"


def test_no_stage_cant_go_with_another_repository():
    from click.testing import CliRunner
    from community_ap_tools.generate.commands import run_cmd
    result = CliRunner().invoke(run_cmd, ["some-room", "--no-stage", "--repo", "https://example.com/ap.git"])
    assert result.exit_code == 2
    assert "can't go with --repo" in result.output


def test_a_second_cap_cant_use_the_stage_while_one_holds_it(tmp_path):
    from community_ap_tools.generate.stage import StageBusy, stage_busy, stage_lock
    stage = tmp_path / "archipelago"

    assert stage_busy(stage) is None
    with stage_lock(stage, "generating room abc"):
        message = stage_busy(stage)
        assert message is not None and "generating room abc" in message and "process" in message
        with pytest.raises(StageBusy, match="generating room abc"):
            with stage_lock(stage, "updating Archipelago"):
                pass
    # Let go of once the holder is done
    assert stage_busy(stage) is None
    with stage_lock(stage, "updating Archipelago"):
        pass


def test_the_stage_is_let_go_of_when_its_holder_dies(tmp_path):
    import subprocess
    import sys
    from community_ap_tools.generate.stage import stage_busy
    stage = tmp_path / "archipelago"
    holder = subprocess.Popen([sys.executable, "-c", (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from community_ap_tools.generate.stage import stage_lock\n"
        f"with stage_lock(Path({str(stage)!r}), 'generating room abc'):\n"
        "    print('held', flush=True)\n"
        "    time.sleep(60)\n"
    )], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert "generating room abc" in (stage_busy(stage) or "")
    finally:
        holder.kill()
        holder.wait()
    assert stage_busy(stage) is None


def test_cap_gen_stage_refuses_while_the_stage_is_held(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from community_ap_tools.config import Config
    from community_ap_tools.generate import commands
    from community_ap_tools.generate.stage import stage_lock
    stage = tmp_path / "archipelago"
    monkeypatch.setattr(commands.Config, "load", classmethod(lambda cls: Config(stage_dir=str(stage))))
    monkeypatch.setattr(commands, "_do_stage", lambda *a, **k: pytest.fail("changed the stage"))
    with stage_lock(stage, "generating room abc"):
        result = CliRunner().invoke(commands.stage_cmd, [])
    assert result.exit_code == 1
    assert "Another cap is using Archipelago's stage: generating room abc" in result.output
