"""The Auto switches and the research model (data/settings.json): both switches on and no model chosen by default,
a missing or corrupt file counts as the defaults, a save merges the given values and writes the file atomically."""

import json

import pytest

from tracker import settings
from tracker.settings import DEFAULTS, MODELS, SETTINGS_FILE, load, research_model, save

ON = {"auto_research": True, "auto_refresh": True, "research_model": None}


def _file(home):
    return home / "data" / SETTINGS_FILE


def _write(home, text):
    _file(home).parent.mkdir(parents=True, exist_ok=True)
    _file(home).write_text(text, encoding="utf-8")


def test_defaults_when_the_file_is_missing(home):
    assert not _file(home).exists()
    assert load() == ON == DEFAULTS
    assert not _file(home).exists(), "loading never writes"


@pytest.mark.parametrize(
    "text",
    [
        "", "{", "not json", "[]", "null", '"on"', '{"auto_research": "no"}', '{"auto_refresh": 0}',
        '{"research_model": "claude-fable-5"}', '{"research_model": 3}',
    ],
)
def test_a_corrupt_file_counts_as_the_defaults(home, text):
    _write(home, text)
    assert load() == ON


def test_a_partly_valid_file_keeps_its_good_values(home):
    _write(home, '{"auto_research": false, "auto_refresh": "x", "research_model": "claude-haiku-5-5", "other": 1}')
    assert load() == {"auto_research": False, "auto_refresh": True, "research_model": "claude-haiku-5-5"}


def test_save_merges_and_round_trips(home):
    assert save({"auto_research": False}) == ON | {"auto_research": False}
    assert json.loads(_file(home).read_text(encoding="utf-8")) == {"auto_research": False, "auto_refresh": True}
    assert save({"auto_refresh": False}) == ON | {"auto_research": False, "auto_refresh": False}
    assert save({"research_model": "claude-sonnet-5-5"})["research_model"] == "claude-sonnet-5-5"
    assert load() == {"auto_research": False, "auto_refresh": False, "research_model": "claude-sonnet-5-5"}
    assert save({"auto_research": True, "auto_refresh": True})["research_model"] == "claude-sonnet-5-5"


def test_save_writes_through_the_atomic_helper(home, monkeypatch):
    written = []
    real = settings.atomic_write_text
    monkeypatch.setattr(settings, "atomic_write_text", lambda path, text: written.append(path) or real(path, text))
    save({"auto_refresh": False})
    assert written == [_file(home)]
    assert not list(_file(home).parent.glob("*.tmp")), "no temp file left behind"


@pytest.mark.parametrize(
    "bad",
    [
        None, [], "x", {}, {"auto_research": 1}, {"auto_refresh": "true"}, {"auto_research": None}, {"other": True},
        {"research_model": "claude-fable-5"}, {"research_model": None}, {"research_model": ""},
        {"research_model": True}, {"auto_research": True, "research_model": "gpt-4"},
    ],
)
def test_save_refuses_anything_but_known_values(home, bad):
    with pytest.raises(ValueError):
        save(bad)
    assert not _file(home).exists()


def test_validate_names_the_problem():
    assert settings.validate({"auto_research": True, "research_model": "claude-opus-5-5"}) is None
    assert "auto_research" in settings.validate({"auto_research": "yes"})
    assert "nope" in settings.validate({"nope": True})
    assert "research_model" in settings.validate({"research_model": "claude-fable-5"})


def test_the_models_are_opus_sonnet_and_haiku_without_fable():
    assert [m for m, _ in MODELS] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    assert dict(MODELS)["claude-opus-5-5"] == "Opus 5.5 (default, deepest)"
    assert dict(MODELS)["claude-sonnet-5-5"] == "Sonnet 5.5 (faster, cheaper)"
    assert dict(MODELS)["claude-haiku-5-5"] == "Haiku 5.5 (fastest, cheapest, lightest analysis)"
    assert not any("fable" in m for m, _ in MODELS)


def test_research_model_falls_back_to_the_configured_one(home):
    assert research_model("claude-opus-5-5") == "claude-opus-5-5"
    _write(home, '{"research_model": "nonsense"}')
    assert research_model("claude-opus-5-5") == "claude-opus-5-5"
    save({"research_model": "claude-haiku-5-5"})
    assert research_model("claude-opus-5-5") == "claude-haiku-5-5"
