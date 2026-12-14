from pathlib import Path

import httpx
import pytest
import yaml

from community_ap_tools.config import Config
from community_ap_tools.generate.community import CommunityFileError
from community_ap_tools.generate.meta import (
    MetaError,
    download_meta,
    filter_meta,
    load_meta,
    resolve_meta,
    write_meta,
)

# The Community AP meta file, which `cap` downloads from the repository
REPO_META = Path(__file__).parents[1] / "meta.yaml"
URL = "https://example.com/meta.yaml"
META = b"meta_description: Community AP\nPokemon Crystal:\n  progression_balancing: 35\n"


def test_the_repositorys_meta_file_loads():
    meta = load_meta(REPO_META)
    assert meta["meta_description"]
    assert meta["Pokemon Crystal"]["progression_balancing"] == 35


def test_cap_downloads_the_repositorys_meta_file():
    assert Config().community_file_url("meta.yaml").endswith("/community-ap-tools/main/meta.yaml")


class FakeServer:
    """Serves the meta file with an ETag, as GitHub does, and records the requests."""

    def __init__(self, content: bytes = META, etag: str = '"v1"'):
        self.content = content
        self.etag = etag
        self.requests: list[httpx.Request] = []
        self.fail: Exception | None = None
        self.status = 200

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail:
            raise self.fail
        if self.status != 200:
            return httpx.Response(self.status)
        if request.headers.get("if-none-match") == self.etag:
            return httpx.Response(304)
        return httpx.Response(200, content=self.content, headers={"etag": self.etag})

    def download(self, cache_dir: Path):
        return download_meta(cache_dir, URL, transport=httpx.MockTransport(self.handle))


def test_download_saves_the_meta_file(tmp_path):
    server = FakeServer()
    source = server.download(tmp_path)
    assert source.path == tmp_path / "meta.yaml"
    assert source.path.read_bytes() == META
    assert source.warning is None
    assert source.description.startswith("Community AP meta.yaml (sha256 ")
    assert "if-none-match" not in server.requests[0].headers


def test_an_unchanged_meta_file_isnt_downloaded_again(tmp_path):
    server = FakeServer()
    server.download(tmp_path)
    source = server.download(tmp_path)
    assert server.requests[1].headers["if-none-match"] == '"v1"'
    assert source.path.read_bytes() == META
    assert source.warning is None


def test_a_changed_meta_file_replaces_the_saved_one(tmp_path):
    server = FakeServer()
    server.download(tmp_path)
    server.content, server.etag = META + b"Hades:\n  fatesanity: false\n", '"v2"'
    source = server.download(tmp_path)
    assert b"Hades" in source.path.read_bytes()
    assert source.warning is None


@pytest.mark.parametrize("failure", ["unreachable", "status", "not a meta file"])
def test_a_failed_download_uses_the_saved_meta_file(tmp_path, failure):
    server = FakeServer()
    server.download(tmp_path)
    if failure == "unreachable":
        server.fail = httpx.ConnectError("no network")
    elif failure == "status":
        server.status = 500
    else:
        server.content, server.etag = b"<html>Not found</html>", '"v2"'
    source = server.download(tmp_path)
    assert source.path.read_bytes() == META
    assert source.warning and "Couldn't check for a newer" in source.warning


@pytest.mark.parametrize("failure", ["unreachable", "not a meta file"])
def test_a_failed_first_download_says_what_to_do(tmp_path, failure):
    server = FakeServer()
    if failure == "unreachable":
        server.fail = httpx.ConnectError("no network")
    else:
        server.content = b"just: yaml\n"
    with pytest.raises(CommunityFileError, match="--meta FILE"):
        server.download(tmp_path)
    assert not (tmp_path / "meta.yaml").exists()


def test_a_damaged_saved_meta_file_is_downloaded_again(tmp_path):
    server = FakeServer()
    server.download(tmp_path)
    (tmp_path / "meta.yaml").write_text("not: a meta file\n")
    source = server.download(tmp_path)
    assert "if-none-match" not in server.requests[1].headers
    assert source.path.read_bytes() == META


def test_a_meta_file_given_is_used_as_it_is(tmp_path):
    path = tmp_path / "mine.yaml"
    path.write_text("meta_description: mine\n")
    source = resolve_meta(path, tmp_path / "cache", URL)
    assert source.path == path
    assert not (tmp_path / "cache").exists()

    path.write_text("not a meta file\n")
    with pytest.raises(MetaError, match="meta_description"):
        resolve_meta(path, tmp_path / "cache", URL)


def test_filter_keeps_installed_games_and_known_options():
    meta = {
        "meta_description": "test",
        None: {"progression_balancing": 50},
        "Pokemon Crystal": {"progression_balancing": 35, "grasssanity": "off", "not_an_option": 1},
        "Hades": {"fatesanity": False},
        "Clique": {"triggers": [{"option_name": "x"}]},
    }
    games = {
        "Pokemon Crystal": ["progression_balancing", "grasssanity"],
        "Clique": ["hard_mode"],
    }

    result = filter_meta(meta, games)

    assert result.meta == {
        "meta_description": "test",
        None: {"progression_balancing": 50},
        "Pokemon Crystal": {"progression_balancing": 35, "grasssanity": "off"},
        "Clique": {"triggers": [{"option_name": "x"}]},
    }
    assert result.dropped_games == ["Hades"]
    assert result.dropped_options == [("Pokemon Crystal", "not_an_option")]
    # The input isn't changed
    assert "not_an_option" in meta["Pokemon Crystal"]


def test_filter_meta_with_no_games_keeps_only_description():
    result = filter_meta(load_meta(REPO_META), {})
    assert list(result.meta) == ["meta_description"]


def test_write_meta_round_trips(tmp_path):
    meta = {"meta_description": "test", "Pokemon Crystal": {"start_hints": []}}
    path = tmp_path / "meta.yaml"
    write_meta(meta, path)
    assert yaml.safe_load(path.read_text()) == meta


def test_load_meta_rejects_files_without_description(tmp_path):
    path = tmp_path / "meta.yaml"
    path.write_text("Pokemon Crystal:\n  dexsanity: 0\n")
    with pytest.raises(ValueError, match="meta_description"):
        load_meta(path)


def test_filter_drops_sections_left_empty():
    meta = {"meta_description": "test", "Yacht Dice": {"include_scores": []}}
    result = filter_meta(meta, {"Yacht Dice": ["minimal_number_of_dice_and_rolls"]})
    assert result.meta == {"meta_description": "test"}
    assert result.dropped_options == [("Yacht Dice", "include_scores")]


def test_filter_drops_sections_with_every_option_commented_out():
    meta = yaml.safe_load("meta_description: x\nHades:\n#  fatesanity: false\n")
    assert meta["Hades"] is None
    filtered = filter_meta(meta, {"Hades": ["fatesanity"]})
    assert "Hades" not in filtered.meta
