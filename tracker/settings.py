"""The page's Auto switches and research model, in data/settings.json:

    {"auto_research": true, "auto_refresh": true, "research_model": "claude-sonnet-5-5"}

- auto_research: the 6:10 AM scheduled run and the catch-up at login run; off, only a manual run does.
- auto_refresh: the market loop's cycles every 5 minutes; off, only "Refresh now" runs one (and so the simulated
  accounts don't trade).
- research_model: which Claude model a research run uses, one of MODELS; unset, watchlist.toml's [research] model.

A missing file, or a corrupt one, means both switches on and no model chosen; a bad value counts as unset.
Loading never writes. A save merges the given values into the file and writes it atomically.
"""

import json
from pathlib import Path

from tracker.config import paths
from tracker.snapshot import atomic_write_text

SETTINGS_FILE = "settings.json"
FLAGS = ("auto_research", "auto_refresh")
MODEL_KEY = "research_model"
# The models a research run may use, with the page's labels; the first is the default.
MODELS = (
    ("claude-opus-5-5", "Opus 5.5 (default, deepest)"),
    ("claude-sonnet-5-5", "Sonnet 5.5 (faster, cheaper)"),
    ("claude-haiku-5-5", "Haiku 5.5 (fastest, cheapest, lightest analysis)"),
)
MODEL_IDS = tuple(model for model, _ in MODELS)
DEFAULTS = {"auto_research": True, "auto_refresh": True, MODEL_KEY: None}


def _path() -> Path:
    return paths().data / SETTINGS_FILE


def _valid(key: str, value) -> bool:
    if key in FLAGS:
        return isinstance(value, bool)
    return key == MODEL_KEY and isinstance(value, str) and value in MODEL_IDS


def validate(changes) -> str | None:
    """Why `changes` can't be saved, or None when it can: a non-empty object of known keys, the switches
    true or false and the model one of MODELS."""
    if not isinstance(changes, dict) or not changes:
        return f"Send a JSON object with any of {', '.join((*FLAGS, MODEL_KEY))}"
    for key, value in changes.items():
        if key in FLAGS and not _valid(key, value):
            return f"{key} must be true or false"
        if key == MODEL_KEY and not _valid(key, value):
            return f"{MODEL_KEY} must be one of {', '.join(MODEL_IDS)}"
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
    current = load() | changes
    stored = {key: value for key, value in current.items() if value is not None}
    atomic_write_text(_path(), json.dumps(stored, indent=1))
    return current


def research_model(configured: str) -> str:
    """The model research uses: the chosen one, else `configured` (watchlist.toml's)."""
    return load()[MODEL_KEY] or configured
