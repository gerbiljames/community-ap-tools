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
