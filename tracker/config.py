"""Paths, watchlist settings and every tunable constant for the tracker."""

import os
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parent.parent

# --- Constants: the only place weights and thresholds live -------------------

TREND_WEIGHTS = {"trend": 0.40, "momentum": 0.40, "sentiment": 0.20}
TREND_DISTANCE_FULL = 0.20; TREND_MIN_HISTORY = 200; TREND_PICKS = 5
RET_3M_DAYS = 63; RET_6M_DAYS = 126
EARNINGS_FLAG_DAYS = 7; EXTENDED_ABOVE_MA50 = 0.15
SENTIMENT_WINDOW_HOURS = 72; SENTIMENT_MIN_HEADLINES = 3; SENTIMENT_WORD_CUTOFF = 0.10
DAY_POINTS = {"move": 35, "rvol": 30, "range": 20, "catalyst": 15}
DAY_MOVE_FULL = 0.05; DAY_RVOL_FULL = 3.0; DAY_RANGE_FULL = 0.05
DAY_GATE_ATR_FRACTION = 0.5; DAY_GATE_RVOL = 1.5
DAY_MIN_HISTORY = 14; DAY_MIN_DOLLAR_VOLUME = 50_000_000; DAY_PICKS = 3
ATR_DAYS = 14; RVOL_LOOKBACK_SESSIONS = 10; FALLBACK_RVOL_DAYS = 20; DOLLAR_VOLUME_DAYS = 20
PRICE_REFRESH_SECONDS = 300; SLOW_REFRESH_SECONDS = 1800; STALE_DATA_MINUTES = 15
EVENTS_WINDOW_DAYS = 14
RESEARCH_LOCK_STALE_MINUTES = 30; RESEARCH_POLL_SECONDS = 15; ANALYSIS_STALE_HOURS = 24
MIN_ANALYSIS_CHARS = 1500

# Full-day NYSE closures, checked against nyse.com/markets/hours-calendars.
NYSE_HOLIDAYS: frozenset[date] = frozenset(
    date(year, month, day)
    for year, days in {
        2026: [(1, 1), (1, 19), (2, 16), (4, 3), (5, 25), (6, 19), (7, 3), (9, 7), (11, 26), (12, 25)],
        2027: [(1, 1), (1, 18), (2, 15), (3, 26), (5, 31), (6, 18), (7, 5), (9, 6), (11, 25), (12, 24)],
    }.items()
    for month, day in days
)

KINDS = ("stock", "etf", "leveraged")


class ConfigError(ValueError):
    """The watchlist file is missing something or holds an invalid value."""


# --- Paths -------------------------------------------------------------------


@dataclass(frozen=True)
class Paths:
    home: Path
    watchlist: Path
    events: Path
    analysis: Path
    data: Path
    logs: Path
    prompt: Path

    def __post_init__(self):
        self.data.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(parents=True, exist_ok=True)


def paths() -> Paths:
    """Locations under the home folder: STOCKTRACKER_HOME if set, else ROOT."""
    env_home = os.environ.get("STOCKTRACKER_HOME")
    home = Path(env_home) if env_home else ROOT
    return Paths(
        home=home,
        watchlist=home / "watchlist.toml",
        events=home / "events.toml",
        analysis=home / "analysis.md",
        data=home / "data",
        logs=home / "logs",
        prompt=ROOT / "prompts" / "research.md",
    )


# --- Watchlist ---------------------------------------------------------------


@dataclass(frozen=True)
class Ticker:
    symbol: str
    name: str
    kind: Literal["stock", "etf", "leveraged"]
    news_query: str
    aliases: tuple[str, ...]
    tracks: str = ""


@dataclass(frozen=True)
class Settings:
    tickers: tuple[Ticker, ...]
    research_model: str
    research_timeout_minutes: int

    def by_symbol(self, symbol: str) -> Ticker:
        for ticker in self.tickers:
            if ticker.symbol == symbol:
                return ticker
        raise KeyError(symbol)


def _ticker(index: int, raw: dict) -> Ticker:
    symbol = raw.get("symbol")
    if not symbol:
        raise ConfigError(f"ticker #{index} has no symbol")
    name = raw.get("name")
    if not name:
        raise ConfigError(f"{symbol}: name is required")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ConfigError(f"{symbol}: kind must be one of {', '.join(KINDS)}, got {kind!r}")
    return Ticker(
        symbol=symbol,
        name=name,
        kind=kind,
        news_query=raw.get("news_query") or name,
        aliases=tuple(raw.get("aliases") or (name,)),
        tracks=raw.get("tracks", ""),
    )


def load_settings(path: Path | None = None) -> Settings:
    """Read and validate the watchlist; defaults to the one in the home folder."""
    path = path or paths().watchlist
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc

    tickers = []
    seen = set()
    for index, entry in enumerate(raw.get("ticker", []), start=1):
        ticker = _ticker(index, entry)
        if ticker.symbol in seen:
            raise ConfigError(f"{ticker.symbol}: duplicate symbol")
        seen.add(ticker.symbol)
        tickers.append(ticker)

    research = raw.get("research", {})
    try:
        model = research["model"]
        timeout = research["timeout_minutes"]
    except KeyError as exc:
        raise ConfigError(f"[research] is missing {exc.args[0]}") from exc
    return Settings(tickers=tuple(tickers), research_model=model, research_timeout_minutes=timeout)
