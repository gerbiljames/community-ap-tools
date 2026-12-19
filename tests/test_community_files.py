"""The meta file, limits and patches in this repository, and the script that checks them against the
games' worlds."""

import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from check_worlds import read_index, version_key  # noqa: E402


class UniqueKeyLoader(yaml.SafeLoader):
    """Refuses a key given twice, where YAML would quietly use the last one."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        twice = {key for key in keys if keys.count(key) > 1}
        if twice:
            raise ValueError(f"{', '.join(map(str, twice))} is there twice{node.start_mark}")
        return super().construct_mapping(node, deep)


def test_a_repeated_key_is_refused():
    with pytest.raises(ValueError, match="TUNIC is there twice"):
        yaml.load("TUNIC:\n  a: 1\nTUNIC:\n  b: 1\n", UniqueKeyLoader)


@pytest.mark.parametrize("name", ["meta.yaml", "host.yaml", "limits.yaml", "patches/patches.yaml"])
def test_no_game_or_option_is_there_twice(name):
    yaml.load((REPO / name).read_text(encoding="utf-8"), UniqueKeyLoader)


def test_versions_sort_as_semver():
    versions = ["0.9.0", "0.10.0-beta", "0.10.0-beta2", "0.10.0", "0.10.0+hotfix", "0.10.0+hotfix3", "0.10.1", "1.0.0"]
    assert sorted(reversed(versions), key=version_key) == versions


def test_the_index_gives_the_releases_for_this_archipelago(tmp_path):
    (tmp_path / "index").mkdir()
    (tmp_path / "index.lock").write_text('[game]\n"1.0.0" = "abc"\n')
    (tmp_path / "index" / "game.toml").write_text("""
name = "Some Game"
default_url = "https://example.com/{{version}}/game.apworld"
[versions]
"1.0.0" = {}
"1.1.0" = { url = "https://example.com/other.apworld" }
"0.9.0" = { local = "../apworlds/game-0.9.0.apworld" }
[releases]
"1.1.0" = { max_ap_version = "0.6.7" }
"2.0.0" = { min_ap_version = "0.6.8" }
""")
    (tmp_path / "index" / "core.toml").write_text('name = "Core Game"\nsupported = true\n')

    def found(archipelago):
        return [(r.version, r.url, r.sha256) for r in read_index(tmp_path, archipelago)["Some Game"]]

    old = ("1.0.0", "https://example.com/1.0.0/game.apworld", "abc")
    assert found("0.6.7") == [("1.1.0", "https://example.com/other.apworld", None), old]
    assert found("0.6.8") == [("2.0.0", "https://example.com/2.0.0/game.apworld", None), old]
    assert read_index(tmp_path, "0.6.8")["Core Game"] == []
