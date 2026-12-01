"""The page's Auto switches and research model, in data/settings.json:

    {"auto_research": true, "auto_refresh": true, "research_provider": "openai", "research_model": "gpt-6.2-sol"}

- auto_research: the 6:10 AM scheduled run and the catch-up at login run; off, only a manual run does.
- auto_refresh: the market loop's cycles every 5 minutes; off, only "Refresh now" runs one (and so the simulated
  accounts don't trade).
- research_provider: who writes the research, one of tracker.providers.PROVIDER_IDS; unset, the Claude Code CLI.
- research_model: the model, free text (the page suggests some per provider); unset, the provider's default, or for
  the Claude Code CLI watchlist.toml's [research] model. Choosing another provider clears it unless the same
  save names one. No API key is ever stored here: keys live in the environment or .env (tracker.providers.env).
- My position sizing (the user's own money, nothing to do with the simulated accounts and their 15% risk), used by
  tracker.mysize for the plan cards' "Your position":
  - account_size: dollars; unset (the default) hides "Your position" behind a hint. null clears it.
  - max_per_stock_pct: at most this % of the account in one stock (10).
  - risk_per_trade_pct: the % of the account lost if the stop is hit (2).
  - scale_for_market: true (the default) scales the size by the Rules account's mood and volatility factors.
  A value equal to its default isn't written to the file.

A missing file, or a corrupt one, means both switches on and no model chosen; a bad value counts as unset.
Loading never writes. A save merges the given values into the file and writes it atomically.
"""

import json
import math
import re
from pathlib import Path

from tracker import providers
from tracker.config import paths
from tracker.snapshot import atomic_write_text

SETTINGS_FILE = "settings.json"
FLAGS = ("auto_research", "auto_refresh", "wake_for_market")
MODEL_KEY = "research_model"
PROVIDER_KEY = "research_provider"
# The Claude models the page suggests for the Claude Code CLI, with their labels; the first is the default.
MODELS = providers.CLAUDE_MODELS
MODEL_IDS = tuple(model for model, _ in MODELS)
# A model name: any provider's id style (letters, digits, . _ : / @ + -), no spaces, so it is safe as an argument.
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,99}")
SCALE_KEY = "scale_for_market"
ACCOUNT_KEY = "account_size"
# The sizing numbers: each key's allowed range, inclusive. account_size may also be None (unset).
SIZING_RANGES = {
    ACCOUNT_KEY: (100.0, 1_000_000_000.0),
    "max_per_stock_pct": (1.0, 100.0),
    "risk_per_trade_pct": (0.1, 10.0),
}
SIZING_DEFAULTS = {ACCOUNT_KEY: None, "max_per_stock_pct": 10.0, "risk_per_trade_pct": 2.0, SCALE_KEY: True}
DEFAULTS = {"auto_research": True, "auto_refresh": True, "wake_for_market": False, PROVIDER_KEY: None, MODEL_KEY: None} | SIZING_DEFAULTS


def _path() -> Path:
    return paths().data / SETTINGS_FILE


def _number(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _valid(key: str, value) -> bool:
    if key in FLAGS or key == SCALE_KEY:
        return isinstance(value, bool)
    if key in SIZING_RANGES:
        if key == ACCOUNT_KEY and value is None:
            return True
        low, high = SIZING_RANGES[key]
        return _number(value) and low <= value <= high
    if key == PROVIDER_KEY:
        return isinstance(value, str) and value in providers.PROVIDER_IDS
    return key == MODEL_KEY and isinstance(value, str) and MODEL_NAME.fullmatch(value) is not None


def _range_words(key: str) -> str:
    low, high = SIZING_RANGES[key]
    if key == ACCOUNT_KEY:
        return f"{ACCOUNT_KEY} must be a number of dollars from {low:,.0f} to {high:,.0f}, or null to clear it"
    return f"{key} must be a number from {low:g} to {high:g}"


def validate(changes) -> str | None:
    """Why `changes` can't be saved, or None when it can: a non-empty object of known keys, the switches
    true or false, the provider a known one and the model a plain model name."""
    if not isinstance(changes, dict) or not changes:
        return f"Send a JSON object with any of {', '.join(DEFAULTS)}"
    for key, value in changes.items():
        if key in FLAGS and not _valid(key, value):
            return f"{key} must be true or false"
        if key == MODEL_KEY and not _valid(key, value):
            return f"{MODEL_KEY} must be a model name: letters, digits and . _ : / @ + -, at most 100 characters"
        if key == PROVIDER_KEY and not _valid(key, value):
            return f"{PROVIDER_KEY} must be one of {', '.join(providers.PROVIDER_IDS)}"
        if key == SCALE_KEY and not _valid(key, value):
            return f"{SCALE_KEY} must be true or false"
        if key in SIZING_RANGES and not _valid(key, value):
            return _range_words(key)
        if key not in DEFAULTS:
            return f"unknown setting: {str(key)[:40]}"
    return None


def load() -> dict:
    """The saved values over the defaults; anything unreadable or invalid counts as its default."""
    current = dict(DEFAULTS)
    try:
        stored = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return current
    if isinstance(stored, dict):
        current |= {key: stored[key] for key in DEFAULTS if key in stored and _valid(key, stored[key])}
    return current


def save(changes: dict) -> dict:
    """Merge `changes` into the file and return every value; ValueError (and nothing written) when invalid."""
    problem = validate(changes)
    if problem is not None:
        raise ValueError(problem)
    before = load()
    current = before | changes
    if PROVIDER_KEY in changes and MODEL_KEY not in changes and changes[PROVIDER_KEY] != before[PROVIDER_KEY]:
        current[MODEL_KEY] = None  # another provider's model name means nothing here: use the new one's default
    stored = {
        key: value for key, value in current.items()
        if value is not None and not (key in SIZING_DEFAULTS and value == SIZING_DEFAULTS[key])
    }
    atomic_write_text(_path(), json.dumps(stored, indent=1))
    return current


def research_provider() -> str:
    """The provider research uses: the chosen one, else the Claude Code CLI."""
    return load()[PROVIDER_KEY] or providers.CLI


def research_model(configured: str) -> str:
    """The model research uses: the chosen one, else for the Claude Code CLI `configured` (watchlist.toml's), else
    the provider's default."""
    current = load()
    provider = current[PROVIDER_KEY] or providers.CLI
    return current[MODEL_KEY] or (configured if provider == providers.CLI else providers.default_model(provider))


def sizing() -> dict:
    """The position-sizing settings: account_size (None until set), max_per_stock_pct, risk_per_trade_pct and
    scale_for_market."""
    current = load()
    return {key: current[key] for key in SIZING_DEFAULTS}
