import json
from pathlib import Path

import httpx
import pytest

from community_ap_tools.generate import pipeline
from community_ap_tools.generate.limits import (
    Limit,
    LimitsError,
    download_limits,
    fit_limits,
    load_limits,
    parse_limits,
    resolve_limits,
    write_fitted,
)

REPO_LIMITS = Path(__file__).parents[1] / "limits.yaml"
JIGSAW_OPTIONS = {"Jigsaw": ["number_of_pieces", "orientation"]}
JIGSAW_RANGES = {"Jigsaw": {"number_of_pieces": (4, 2000)}}


def test_the_repositorys_limits_load():
    limits = load_limits(REPO_LIMITS)
    assert limits["Jigsaw"]["number_of_pieces"] == Limit(max=500)


def test_parse_limits():
    limits = parse_limits("Jigsaw:\n  number_of_pieces:\n    min: 10\n    max: 500\n", "p")
    assert limits == {"Jigsaw": {"number_of_pieces": Limit(10, 500)}}
    assert parse_limits("# nothing yet\n", "p") == {}


@pytest.mark.parametrize("text, message", [
    ("- Jigsaw\n", "should map games"),
    ("Jigsaw: 500\n", "should map option names"),
    ("Jigsaw:\n  number_of_pieces: 500\n", "should have a `min`, a `max` or both"),
    ("Jigsaw:\n  number_of_pieces:\n    maximum: 500\n", "only `min` and `max`"),
    ("Jigsaw:\n  number_of_pieces:\n    max: lots\n", "whole number"),
    ("Jigsaw:\n  number_of_pieces:\n    max: true\n", "whole number"),
    ("Jigsaw:\n  number_of_pieces:\n    min: 10\n    max: 5\n", "min is more than max"),
    ("Jigsaw: [\n", "isn't valid YAML"),
])
def test_parse_limits_rejects_mistakes(text, message):
    with pytest.raises(ValueError, match=message):
        parse_limits(text, "limits.yaml")


def test_fit_narrows_the_range_and_describes_it():
    fitted = fit_limits({"Jigsaw": {"number_of_pieces": Limit(max=500)}}, {"Jigsaw"}, JIGSAW_OPTIONS, JIGSAW_RANGES)
    assert fitted.ranges == {"Jigsaw": {"number_of_pieces": (4, 500)}}
    assert fitted.described == ["Jigsaw: number_of_pieces at most 500 (was up to 2000)"]
    assert fitted.warnings == []

    both = fit_limits({"Jigsaw": {"number_of_pieces": Limit(10, 500)}}, {"Jigsaw"}, JIGSAW_OPTIONS, JIGSAW_RANGES)
    assert both.described == ["Jigsaw: number_of_pieces 10–500 (was 4–2000)"]


def test_fit_leaves_out_games_nobody_plays_without_a_word():
    fitted = fit_limits({"Jigsaw": {"number_of_pieces": Limit(max=500)}}, {"Hades"}, JIGSAW_OPTIONS, JIGSAW_RANGES)
    assert fitted.ranges == {} and fitted.warnings == []


def test_fit_warns_about_limits_it_cant_apply():
    fitted = fit_limits({"Jigsaw": {
        "not_an_option": Limit(max=1),
        "orientation": Limit(max=1),
        "number_of_pieces": Limit(min=3000),
    }}, {"Jigsaw"}, JIGSAW_OPTIONS, JIGSAW_RANGES)
    assert fitted.ranges == {}
    assert len(fitted.warnings) == 3
    assert "doesn't have" in fitted.warnings[0]
    assert "isn't a number option" in fitted.warnings[1]
    assert "would leave no values" in fitted.warnings[2]


def test_fit_skips_a_limit_that_changes_nothing():
    fitted = fit_limits({"Jigsaw": {"number_of_pieces": Limit(max=5000)}}, {"Jigsaw"}, JIGSAW_OPTIONS, JIGSAW_RANGES)
    assert fitted.ranges == {} and fitted.described == [] and fitted.warnings == []


def test_write_fitted(tmp_path):
    fitted = fit_limits({"Jigsaw": {"number_of_pieces": Limit(max=500)}}, {"Jigsaw"}, JIGSAW_OPTIONS, JIGSAW_RANGES)
    path = write_fitted(fitted, tmp_path / "limits.json")
    assert json.loads(path.read_text()) == {"Jigsaw": {"number_of_pieces": {"min": 4, "max": 500}}}


def test_resolve_limits(tmp_path):
    assert resolve_limits(None, True, tmp_path, "https://example.com/limits.yaml") is None

    mine = tmp_path / "mine.yaml"
    mine.write_text("Jigsaw:\n  number_of_pieces:\n    max: 100\n")
    assert resolve_limits(mine, False, tmp_path / "cache", "https://example.com/limits.yaml").path == mine

    mine.write_text("Jigsaw: 100\n")
    with pytest.raises(LimitsError):
        resolve_limits(mine, False, tmp_path / "cache", "https://example.com/limits.yaml")


def test_download_limits(tmp_path):
    content = REPO_LIMITS.read_bytes()

    def handle(request):
        return httpx.Response(200, content=content, headers={"etag": '"1"'})

    source = download_limits(tmp_path, "https://example.com/limits.yaml", transport=httpx.MockTransport(handle))
    assert source.path == tmp_path / "limits.yaml"
    assert source.path.read_bytes() == content
    assert source.description.startswith("Community AP limits.yaml (sha256 ")


def _prepare(tmp_path, monkeypatch, limits_text):
    stage = tmp_path / "stage"
    stage.mkdir(parents=True, exist_ok=True)
    players = tmp_path / "Players"
    players.mkdir(exist_ok=True)
    (players / "a.yaml").write_text("name: A\ngame: Jigsaw\n")
    files = pipeline.RoomFiles(run_dir=tmp_path, players_dir=players, apworlds=[], yaml_count=1)
    monkeypatch.setattr(pipeline, "list_games", lambda stage_path, user_dir=None: pipeline.StageWorlds(JIGSAW_OPTIONS, JIGSAW_RANGES))
    monkeypatch.setattr(pipeline, "prepare_meta", lambda meta, games, players_dir: None)
    import community_ap_tools.generate.parallel as parallel
    monkeypatch.setattr(parallel, "ensure_host_yaml", lambda stage_path, user_dir=None: None)
    limits = tmp_path / "limits.yaml"
    limits.write_text(limits_text)
    return pipeline.prepare_generation(stage, files, None, limits)


def test_prepare_generation_writes_the_patches_outside_the_players_folder(tmp_path, monkeypatch):
    prepared = _prepare(tmp_path, monkeypatch, "Jigsaw:\n  number_of_pieces:\n    max: 500\n")
    assert prepared.limits_path == tmp_path / "limits.json"
    assert json.loads(prepared.limits_path.read_text())["Jigsaw"]["number_of_pieces"]["max"] == 500
    assert [p.name for p in (tmp_path / "Players").iterdir()] == ["a.yaml"]

    # A later run without limits for the room's games doesn't reuse the old ones
    again = _prepare(tmp_path, monkeypatch, "Hades:\n  heat:\n    max: 5\n")
    assert again.limits_path is None
    assert not (tmp_path / "limits.json").exists()
