"""The Auto switches and the research model (data/settings.json): both switches on and no model chosen by default,
a missing or corrupt file counts as the defaults, a save merges the given values and writes the file atomically."""

import json

import pytest

from tracker import settings
from tracker.settings import DEFAULTS, MODELS, SETTINGS_FILE, SIZING_DEFAULTS, load, research_model, save, sizing

ON = {"auto_research": True, "auto_refresh": True, "wake_for_market": False, "research_provider": None, "research_model": None} | SIZING_DEFAULTS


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
        '{"research_model": "two words"}', '{"research_model": 3}', '{"research_provider": "skynet"}',
        '{"research_provider": 1}', '{"research_model": "-flag"}',
    ],
)
def test_a_corrupt_file_counts_as_the_defaults(home, text):
    _write(home, text)
    assert load() == ON


def test_a_partly_valid_file_keeps_its_good_values(home):
    _write(home, '{"auto_research": false, "auto_refresh": "x", "research_model": "claude-haiku-5-5", "other": 1}')
    assert load() == ON | {"auto_research": False, "research_model": "claude-haiku-5-5"}


def test_save_merges_and_round_trips(home):
    assert save({"auto_research": False}) == ON | {"auto_research": False}
    assert json.loads(_file(home).read_text(encoding="utf-8")) == {"auto_research": False, "auto_refresh": True, "wake_for_market": False}
    assert save({"auto_refresh": False}) == ON | {"auto_research": False, "auto_refresh": False}
    assert save({"research_model": "claude-sonnet-5-5"})["research_model"] == "claude-sonnet-5-5"
    assert load() == ON | {"auto_research": False, "auto_refresh": False, "research_model": "claude-sonnet-5-5"}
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
        {"research_model": "two words"}, {"research_model": None}, {"research_model": ""},
        {"research_model": True}, {"auto_research": True, "research_provider": "skynet"},
        {"research_provider": None}, {"research_model": "x" * 101}, {"research_model": "--model"},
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
    assert "research_model" in settings.validate({"research_model": "two words"})
    assert "research_provider" in settings.validate({"research_provider": "skynet"})
    assert settings.validate({"research_provider": "openai", "research_model": "gpt-6.2-sol"}) is None


def test_the_models_are_opus_sonnet_and_haiku_without_fable():
    assert [m for m, _ in MODELS] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    assert dict(MODELS)["claude-opus-5-5"] == "Opus 5.5 (default, deepest)"
    assert dict(MODELS)["claude-sonnet-5-5"] == "Sonnet 5.5 (faster, cheaper)"
    assert dict(MODELS)["claude-haiku-5-5"] == "Haiku 5.5 (fastest, cheapest, lightest analysis)"
    assert not any("fable" in m for m, _ in MODELS)


def test_research_model_falls_back_to_the_configured_one(home):
    assert research_model("claude-opus-5-5") == "claude-opus-5-5"
    _write(home, '{"research_model": "not a name"}')
    assert research_model("claude-opus-5-5") == "claude-opus-5-5"
    save({"research_model": "claude-haiku-5-5"})
    assert research_model("claude-opus-5-5") == "claude-haiku-5-5"


# --- My position sizing: the user's own money, not the simulated accounts -----------------------------------------


def test_sizing_defaults_hide_the_feature_until_the_account_size_is_set(home):
    assert SIZING_DEFAULTS == {
        "account_size": None, "max_per_stock_pct": 10.0, "risk_per_trade_pct": 2.0, "scale_for_market": True,
    }
    assert sizing() == SIZING_DEFAULTS
    assert sizing()["account_size"] is None


def test_sizing_saves_and_round_trips_without_storing_its_defaults(home):
    saved = save({"account_size": 140000, "risk_per_trade_pct": 1.5})
    assert saved["account_size"] == 140000 and saved["risk_per_trade_pct"] == 1.5
    stored = json.loads(_file(home).read_text(encoding="utf-8"))
    assert stored["account_size"] == 140000 and stored["risk_per_trade_pct"] == 1.5
    assert "max_per_stock_pct" not in stored and "scale_for_market" not in stored, "defaults stay out of the file"
    save({"scale_for_market": False, "max_per_stock_pct": 25})
    assert sizing() == {"account_size": 140000, "max_per_stock_pct": 25, "risk_per_trade_pct": 1.5,
                        "scale_for_market": False}
    assert load()["auto_research"] is True, "the switches are untouched"


def test_sizing_account_size_can_be_cleared(home):
    save({"account_size": 50000})
    assert save({"account_size": None})["account_size"] is None
    assert "account_size" not in json.loads(_file(home).read_text(encoding="utf-8"))
    assert sizing()["account_size"] is None


@pytest.mark.parametrize(
    "bad",
    [
        {"account_size": 0}, {"account_size": -5}, {"account_size": "140000"}, {"account_size": True},
        {"account_size": 99}, {"account_size": 2e9}, {"max_per_stock_pct": 0}, {"max_per_stock_pct": 101},
        {"max_per_stock_pct": None}, {"risk_per_trade_pct": 0}, {"risk_per_trade_pct": 10.5},
        {"risk_per_trade_pct": "2"}, {"risk_per_trade_pct": False}, {"scale_for_market": 1},
        {"scale_for_market": None}, {"max_per_stock_pct": float("nan")}, {"account_size": float("inf")},
    ],
)
def test_sizing_refuses_bad_values(home, bad):
    with pytest.raises(ValueError):
        save(bad)
    assert not _file(home).exists()
    assert settings.validate(bad) is not None


@pytest.mark.parametrize(
    "text",
    ['{"account_size": -1}', '{"account_size": "x"}', '{"max_per_stock_pct": 500}', '{"risk_per_trade_pct": null}',
     '{"scale_for_market": "yes"}'],
)
def test_a_bad_sizing_value_in_the_file_counts_as_its_default(home, text):
    _write(home, text)
    assert sizing() == SIZING_DEFAULTS
