import hashlib

import pytest
import yaml

from community_ap_tools.generate.meta import bundled_meta_path, filter_meta, load_meta, write_meta

# sha256 of meta.yaml in gist Eijebong/2fb5aebac73d20a01b617d0e0f7e5531 at revision 5c2baea
GIST_SHA256 = "14c0595395087d580cb8f21df31dad9240e517c21deffaed8918ec8cf1c2e7c3"


def test_bundled_meta_is_the_gist():
    assert hashlib.sha256(bundled_meta_path().read_bytes()).hexdigest() == GIST_SHA256


def test_bundled_meta_loads():
    meta = load_meta()
    assert meta["meta_description"]
    assert meta["Pokemon Crystal"]["progression_balancing"] == 35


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


def test_filter_bundled_meta_with_no_games_keeps_only_description():
    result = filter_meta(load_meta(), {})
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
