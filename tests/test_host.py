from pathlib import Path

import httpx
import pytest
import yaml

from community_ap_tools.generate.host import HostError, download_host, load_host, merge_host, parse_host, resolve_host

REPO_HOST = Path(__file__).parents[1] / "host.yaml"
URL = "https://example.com/host.yaml"


def test_the_repository_host_settings():
    assert load_host(REPO_HOST) == {"server_options": {
        "disable_item_cheat": True,
        "hint_cost": 1,
        "collect_mode": "disabled",
        "countdown_mode": "disabled",
    }}


def test_merge_keeps_the_other_settings(tmp_path):
    target = tmp_path / "archipelago" / "host.yaml"
    target.parent.mkdir()
    target.write_text('server_options:\n  hint_cost: 10\n  release_mode: "auto"\n  password: null\n'
                      'generator:\n  race: 0\n')
    merge_host(REPO_HOST, target)
    merged = yaml.safe_load(target.read_text())
    assert merged["generator"] == {"race": 0}
    assert merged["server_options"] == {
        "hint_cost": 1, "release_mode": "auto", "password": None,
        "disable_item_cheat": True, "collect_mode": "disabled", "countdown_mode": "disabled",
    }


def test_merge_without_a_default_host_yaml(tmp_path):
    target = tmp_path / "archipelago" / "host.yaml"
    merge_host(REPO_HOST, target)
    assert load_host(target) == load_host(REPO_HOST)


@pytest.mark.parametrize("text", ["- a", "server_options: 1", "a: ["])
def test_invalid_host_settings(text):
    with pytest.raises(ValueError, match="host.yaml"):
        parse_host(text, "host.yaml")


def test_resolve_uses_a_given_file(tmp_path):
    mine = tmp_path / "mine.yaml"
    mine.write_text("server_options:\n  hint_cost: 5\n")
    assert resolve_host(mine, tmp_path / "cache", URL).path == mine
    mine.write_text("nope")
    with pytest.raises(HostError):
        resolve_host(mine, tmp_path / "cache", URL)


def test_download_host(tmp_path):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=REPO_HOST.read_bytes()))
    source = download_host(tmp_path, URL, transport=transport)
    assert source.path == tmp_path / "host.yaml"
    assert load_host(source.path) == load_host(REPO_HOST)
