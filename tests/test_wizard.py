import pytest

from community_ap_tools.generate import wizard
from community_ap_tools.generate.wizard import RunSettings, ask_settings, describe_settings

USUAL = RunSettings(seed=None, spoiler=1, progression_balancing=True, option_limits=True)


def _answers(monkeypatch, *answers):
    """Answers the wizard's questions in order, and records the questions' messages."""
    remaining = list(answers)
    asked = []

    def fake_ask(question):
        asked.append(question)
        return remaining.pop(0)

    monkeypatch.setattr(wizard, "_ask", fake_ask)
    return asked


def test_the_settings_say_what_a_run_will_do():
    assert describe_settings(USUAL, has_limits=True) == (
        "progression balancing on · spoiler basic · option limits on · random seeds")
    changed = RunSettings(seed=7, spoiler=3, progression_balancing=False, option_limits=False)
    assert describe_settings(changed, has_limits=False) == (
        "progression balancing off · spoiler with the playthrough and paths to the items · seeds from 7")


def test_keeping_the_settings_asks_nothing_more(monkeypatch):
    asked = _answers(monkeypatch, False)
    assert ask_settings(USUAL, has_limits=True) is USUAL
    assert len(asked) == 1


def test_changing_the_settings(monkeypatch):
    asked = _answers(monkeypatch, True, False, 2, False, " 42 ")
    assert ask_settings(USUAL, has_limits=True) == RunSettings(
        seed=42, spoiler=2, progression_balancing=False, option_limits=False)
    assert len(asked) == 5


def test_turning_patches_off(monkeypatch):
    assert "patches on" in describe_settings(USUAL, has_limits=True, has_patches=True)
    asked = _answers(monkeypatch, True, True, 1, True, False, "")
    changed = ask_settings(USUAL, has_limits=True, has_patches=True)
    assert changed == RunSettings(seed=None, spoiler=1, progression_balancing=True, option_limits=True, patches=False)
    assert "patches off" in describe_settings(changed, has_limits=True, has_patches=True)
    assert len(asked) == 6


def test_without_option_limits_there_is_no_limits_question(monkeypatch):
    unlimited = RunSettings(seed=5, spoiler=1, progression_balancing=True, option_limits=False)
    asked = _answers(monkeypatch, True, True, 0, "")
    assert ask_settings(unlimited, has_limits=False) == RunSettings(
        seed=None, spoiler=0, progression_balancing=True, option_limits=False)
    assert len(asked) == 4


@pytest.mark.parametrize("level", [0, 1, 2, 3])
def test_every_spoiler_level_is_named(level):
    assert level in wizard.SPOILER_LEVELS


@pytest.mark.parametrize("answer, count", [("", 1), ("3", 3), (" 4 ", 4)])
def test_the_number_of_generations(monkeypatch, answer, count):
    asked = _answers(monkeypatch, answer)
    assert wizard.ask_parallel() == count
    # Shown as a placeholder, not typed into the box, so a typed number replaces it
    assert asked[0].application.current_buffer.text == ""
