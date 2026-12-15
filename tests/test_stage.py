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


def test_each_repository_has_its_own_checkouts(tmp_path):
    from community_ap_tools.generate.stage import Checkout, current_repo, same_repo
    community = _repo(tmp_path / "community", "community-ap", "community")
    main = _repo(tmp_path / "main", "main", "main AP")
    stages = tmp_path / "stages"

    with Checkout(stages, community, "community-ap") as checkout:
        first = checkout.update()
    with Checkout(stages, main, "main") as checkout:
        info = checkout.update()
    assert info.subject == "main AP" and same_repo(current_repo(info.path) or "", main)
    assert (info.path / "which.txt").read_text() == "main AP"
    assert (first.path / "which.txt").read_text() == "community"
    assert info.path.parent != first.path.parent


def _make_ready(path):
    """Stands in for installing the checkout's dependencies."""
    import json
    import sys
    from community_ap_tools.generate import stage
    stage.venv_python(path).parent.mkdir(parents=True)
    stage.venv_python(path).symlink_to(sys.executable)
    (path / stage._ENV_STAMP).write_text(json.dumps({"requirements": stage._requirements_hash(path)}))


def _commit(repo, text):
    import subprocess
    from pathlib import Path
    (Path(repo) / "which.txt").write_text(text)
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "commit", "-q", "-am", text], check=True)


class _Holder:
    """Another cap, generating with a checkout until it's stopped."""

    def __init__(self, stages, repo, branch):
        import subprocess
        import sys
        self.proc = subprocess.Popen([sys.executable, "-c", (
            "import time\n"
            "from pathlib import Path\n"
            "from community_ap_tools.generate.stage import Checkout\n"
            f"with Checkout(Path({str(stages)!r}), {repo!r}, {branch!r}) as checkout:\n"
            "    checkout.use_as_is()\n"
            "    print('held', flush=True)\n"
            "    time.sleep(60)\n"
        )], stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline().strip() == "held"

    def stop(self):
        self.proc.kill()
        self.proc.wait()


@pytest.fixture
def ready_checkout(tmp_path):
    """A checkout of community-ap, set up, with the branch then moving on a commit."""
    from community_ap_tools.generate.stage import Checkout
    repo = _repo(tmp_path / "community", "community-ap", "first")
    stages = tmp_path / "stages"
    with Checkout(stages, repo, "community-ap") as checkout:
        _make_ready(checkout.update().path)
    _commit(repo, "second")
    return stages, repo


def test_caps_share_a_checkout_and_dont_update_it_under_each_other(ready_checkout):
    from community_ap_tools.generate.stage import Checkout
    stages, repo = ready_checkout
    holder = _Holder(stages, repo, "community-ap")
    try:
        with Checkout(stages, repo, "community-ap") as checkout:
            info = checkout.update()
            # Generates alongside the other, with the commit the other's generations are using
            assert info.subject == "first" and info.behind == 1
            assert (info.path / "which.txt").read_text() == "first"
            assert checkout.ensure_env() is False
            with Checkout(stages, repo, "community-ap") as third:
                assert third.update().behind == 1
    finally:
        holder.stop()
    # Free again, even though its holder was killed: the next one updates it
    with Checkout(stages, repo, "community-ap") as checkout:
        info = checkout.update()
    assert info.subject == "second" and info.behind == 0
    assert (info.path / "which.txt").read_text() == "second"


def test_on_windows_a_held_checkout_is_refused(ready_checkout, monkeypatch):
    from community_ap_tools.generate import stage
    stages, repo = ready_checkout
    monkeypatch.setattr(stage, "SHARED_LOCKS", False)
    holder = _Holder(stages, repo, "community-ap")
    try:
        with stage.Checkout(stages, repo, "community-ap") as checkout:
            with pytest.raises(stage.StageBusy, match="Another cap is using community-ap"):
                checkout.update()
    finally:
        holder.stop()


def test_a_checkout_that_was_never_set_up_cant_be_used_as_it_is(tmp_path):
    from community_ap_tools.generate.stage import Checkout, StageError
    repo = _repo(tmp_path / "community", "community-ap", "first")
    with Checkout(tmp_path / "stages", repo, "community-ap") as checkout:
        with pytest.raises(StageError, match="no checkout of community-ap .* yet"):
            checkout.use_as_is()


def test_cap_gen_stage_leaves_a_checkout_another_cap_is_generating_with(ready_checkout, monkeypatch):
    from click.testing import CliRunner
    from community_ap_tools.config import Config
    from community_ap_tools.generate import commands
    stages, repo = ready_checkout
    monkeypatch.setattr(commands.Config, "load", classmethod(
        lambda cls: Config(stages_dir=str(stages), repo_url=repo, branch="community-ap")))
    holder = _Holder(stages, repo, "community-ap")
    try:
        result = CliRunner().invoke(commands.stage_cmd, [])
    finally:
        holder.stop()
    assert result.exit_code == 0, result.output
    assert "wasn't updated, as another cap is generating with it" in " ".join(result.output.split())
    assert "1 commit behind" in result.output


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
