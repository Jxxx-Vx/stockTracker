"""Paths, watchlist settings and every tunable constant for the tracker."""

import os
import tomllib
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parent.parent

# --- Constants: the only place weights and thresholds live -------------------

TREND_WEIGHTS = {"trend": 0.35, "momentum": 0.30, "strength": 0.15, "sentiment": 0.20}
DAILY_HISTORY = "5y"   # daily bars downloaded: the 52-week high and the highest price held come from them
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
RESEARCH_POLL_SECONDS = 15; ANALYSIS_STALE_HOURS = 24
MIN_ANALYSIS_CHARS = 1500
STRENGTH_FULL_EXCESS = 0.20
BENCHMARKS = ("SPY", "QQQ", "^VIX"); MARKET_BENCHMARK = "QQQ"
SETUP_NEAR_MA200 = 0.95; SETUP_MA50_LOOKBACK = 10; ON_DECK_SHOWN = 3
MOOD_VIX_CALM_BELOW = 20.0; MOOD_VIX_FEAR_FROM = 25.0

# Market breadth (tracker/breadth.py): benchmark ETFs and VIX tenors downloaded with the daily prices, never scored.
BREADTH_SECTORS = {
    "XLK": "Technology", "XLF": "Financials", "XLE": "Energy", "XLV": "Health care", "XLI": "Industrials",
    "XLY": "Consumer discretionary", "XLP": "Consumer staples", "XLU": "Utilities", "XLB": "Materials",
    "XLRE": "Real estate", "XLC": "Communication",
}
BREADTH_EQUAL_WEIGHT = "RSP"; BREADTH_SMALL_CAPS = "IWM"; BREADTH_VIX_SHORT = "^VIX9D"; BREADTH_VIX_LONG = "^VIX3M"
BREADTH_SYMBOLS = (BREADTH_EQUAL_WEIGHT, BREADTH_SMALL_CAPS, *BREADTH_SECTORS, BREADTH_VIX_SHORT, BREADTH_VIX_LONG)
BREADTH_DAYS = 20; BREADTH_MA_DAYS = 50; BREADTH_VIX_AVG_DAYS = 10; BREADTH_SECTORS_SHOWN = 2
BREADTH_BROAD_FROM = -0.01; BREADTH_NARROW_BELOW = -0.03     # relative 20-session return vs SPY: -1pp / -3pp
BREADTH_SECTORS_STRONG_FROM = 7; BREADTH_SECTORS_WEAK_TO = 4  # sectors above their 50-day, of 11
BREADTH_TERM_STRESS_ABOVE = 1.0                               # VIX9D / VIX3M
BREADTH_HEALTHY_FROM = 2; BREADTH_WEAK_TO = -2; BREADTH_MIN_SIGNALS = 3   # the point rule (breadth.breadth_label)
PLAN_WINDOW_MINUTES = 120; PLAN_MIN_BARS = 2; PLAN_SLOPE_PER_HOUR = 0.003      # 0.3% per hour
PLAN_UP_STOP_CHANGE_FRACTION = 0.25; PLAN_DOWN_STOP_ATR = 0.3; PLAN_BREAKOUT_FACTOR = 1.001
PLAN_FALLBACK_TARGET_R = 1.5; PLAN_MIN_REWARD_RISK = 1.5; PLAN_REACHABLE_ATR = 0.5
TREND_BUY_NOW_WITHIN = 0.03; TREND_STOP_BELOW_MA50_ATR = 0.5; TREND_STOP_MIN_ATR = 1.0
ON_DECK_TRIGGER_FACTOR = 1.01; ON_DECK_LOW_DAYS = 20; ON_DECK_MAX_RISK = 0.10
ACCOUNT_START_CASH = 100_000.0; ACCOUNT_RISK_FRACTION = 0.15; ACCOUNT_POSITION_CAP = 1.00; SLIPPAGE = 0.0005
MAX_OPEN_POSITIONS = 10; MAX_DAY_POSITIONS = 3; ACCOUNT_REJECTED_SHOWN = 50   # unfilled orders on the Accounts tab
RULES_DAY_ORDERS_FROM_ET = time(10, 0)    # 7:00 AM PT
RULES_DAY_ORDERS_UNTIL_ET = time(15, 0)   # 12:00 PM PT
RULES_DAY_ORDERS_STOP_BEFORE_CLOSE_MINUTES = 60   # no new day entries in the session's last hour
DAY_EXIT_BAR_ET = time(15, 55)            # the 12:55 PM PT bar
ORDER_STALE_MINUTES = 45; MAX_REPLACEMENTS_PER_TICKER = 2   # Rules day/dip buys: expire unfilled, place again ≤2×
INVALIDATE_RVOL_BELOW = 1.0            # an order in play on volume alone is cancelled when RVOL falls under this
INVALIDATE_HEADLINE_COMPOUND = -0.5    # a fresh headline naming the ticker this negative or worse cancels a buy
BAR_FRESH_MINUTES = 10; EQUITY_GAP_MINUTES = 30
ORDER_REASON_MAX_CHARS = 300; MAX_ORDER_ENTRIES = 50; CLAUDE_TRADES_IN_PROMPT = 20
ORDER_ENTRY_TEXT_CHARS = 40          # text kept from each field of a dropped order entry (its reason keeps 300)
CLAUDE_FOLLOWS_PLAN_WITHIN = 0.001   # Claude's entry and stop within 0.1% of the rule plan's: "followed"
RESEARCH_REFRESH_IF_OLDER_MINUTES = 30; RESEARCH_LOCK_STALE_EXTRA_MINUTES = 10; RESEARCH_DEFAULT_TIMEOUT_MINUTES = 30
RESEARCH_SCHEDULE_PT = time(6, 10); BROWSER_WAIT_SECONDS = 60   # the weekday research task; the page's wait at start
SERVER_HOST = "127.0.0.1"; SERVER_PORT = 8501; REQUEST_HEADER = "X-StockTracker"; PAGE_POLL_SECONDS = 60
REPLACE_RETRY_DELAYS_SECONDS = (0.1, 0.15, 0.2, 0.3)   # a file swap Windows refuses: 5 attempts in all
WATCHLIST_MIN_DAILY_BARS = 14
RSI_DAYS = 14; DIP_RSI_MAX = 35; DIP_RSI_FULL = 20; DIP_STRETCH_ATR = 1.5
DIP_MA200_LOOKBACK = 20; DIP_MA200_FLOOR = 0.85; DIP_MA200_FULL = 0.15
DIP_POINTS = {"oversold": 40, "long_term": 30, "news": 15, "bounce": 15}
DIP_PICKS = 5; DIP_MA_DAYS = 20; DIP_LOW_DAYS = 10
DIP_ENTRY_FACTOR = 1.001; DIP_STOP_ATR = 0.5; DIP_TIME_STOP_DAYS = 10
DIP_RISK_FRACTION = 0.075   # the Rules account's dip buys: half the shared 15% (Task 20)
# The rebound upgrade of the dip plan (scripts/backtest_plans.py chose these; README "Trade plans"): a sharp fall
# arms it for DIP_ARMED_DAYS sessions, the target is a share of the fall back up, and a plan needs this reward:risk.
DIP_DROP_DAYS = 5; DIP_DROP_ATR = 3.0; DIP_DROP_PCT = 0.12; DIP_ARMED_DAYS = 5
DIP_RETRACE = 0.5; DIP_DROP_HIGH_DAYS = 10
DIP_MIN_REWARD_RISK = 1.25

# Discount ladders (tracker/plans.py discount_plan): quality names well off their 52-week high, bought in three
# equal tranches, with one wide stop under the planned average cost. Backtested in scripts/backtest_plans.py.
HIGH_52W_DAYS = 252
DISCOUNT_LEVELS = (0.20, 0.30, 0.40)       # the tranches, below the 52-week high; the first is the eligibility line
DISCOUNT_MAX_DEPTH = 0.60                  # deeper than this below the high: a falling knife, no ladder
DISCOUNT_STOP = 0.25                       # the stop, under the planned average cost
DISCOUNT_TAKE_PART_AT = 0.5                # sell part this share of the way from the average back to the high
DISCOUNT_PART_SOLD = 0.5                   # ... this share of each tranche; the stop then rises to the entry
DISCOUNT_TRAIL_ATR = 3.5                   # the rest trails this many ATRs under the highest close since
DISCOUNT_TIME_STOP_DAYS = 252              # a long horizon: sold at the close after a year
DISCOUNT_COOLDOWN_DAYS = 20                # no new ladder in a name for this many sessions after one ends
DISCOUNT_NAME_CAP = 0.25                   # at most this share of equity in one name, across its tranches
DISCOUNT_RISK_FRACTION = 0.15              # the whole ladder's risk budget before the market's scaling, in thirds
DISCOUNT_MIN_QUALITY = 60                  # Best buys Quality part, 0-100
DISCOUNT_MIN_ANALYSTS = 50                 # Best buys Analysts part, when there is coverage
DISCOUNT_ETF_MIN_BEST = 50                 # an ETF has no fundamentals: its Best buys total instead
DISCOUNT_PICKS = 5

# Regime sizing (tracker/regime.py), for the Rules account and the regime-aware Traders personas; Claude's orders
# keep their own sizing. The risk per trade is the base risk × the mood's factor × the ticker's volatility factor.
REGIME_RISK_FACTORS = {"Risk-on": 1.0, "Mixed": 0.6, "Risk-off": 0.4}   # by the adjusted mood; Unknown: 1.0
# The Rules account's day and dip buys need this reward:risk or better (the plans themselves ask for 1.5).
REGIME_MIN_REWARD_RISK = {"Risk-on": 1.5, "Mixed": 1.75, "Risk-off": 2.0}
# ... and the dip (rebound) buys, from the dip plan's own 1.25 (scripts/backtest_plans.py).
DIP_REGIME_MIN_REWARD_RISK = {"Risk-on": 1.25, "Mixed": 1.5, "Risk-off": 1.75}
# Volatility: ATR(14) as a fraction of the price, from the completed daily bars. Each label holds values below its
# limit: Low <1.5% (GLD, O), Normal 1.5-3.5% (most large caps), High 3.5-6% (PLTR, SOFI, ALAB), Extreme 6% and up
# (the 3× funds on a busy week).
VOLATILITY_BANDS = (("Low", 0.015), ("Normal", 0.035), ("High", 0.06), ("Extreme", float("inf")))
VOLATILITY_RISK_FACTORS = {"Low": 1.0, "Normal": 1.0, "High": 0.7, "Extreme": 0.4}
# Portfolio heat: the open risk, sum of (entry − stop) × shares over open positions and pending buys, over equity.
HEAT_CAP = 0.30        # a new buy is sized down to stay under it
HEAT_MIN_FIT = 0.25    # ... and skipped when what fits is under a quarter of the shares it would otherwise get

# Short selling: cash-secured, no leverage. Opening a short reserves cash equal to 100% of its current value (marked
# to market); the proceeds are held, never spendable. Dividends owed on a short are ignored.
BORROW_FEE_RATE = 0.005    # the borrow fee, a year's rate on the short's entry value, accrued per calendar day held
# The Rules account's shorts by the adjusted mood: full size on Risk-off days, smaller on Mixed, none on Risk-on.
SHORT_REGIME_FACTORS = {"Risk-on": 0.0, "Mixed": 0.6, "Risk-off": 1.0}   # Unknown: 0 (no shorts without a mood)
INVALIDATE_HEADLINE_POSITIVE = 0.5     # a fresh headline naming the ticker this positive or better cancels a short
SHORT_RISK_FRACTION = 0.075   # the Rules account's shorts: half the shared 15%; the backtest found no edge (README)
# The trend short (plans.trend_short_plan), from scripts/backtest_plans.py: within SHORT_RALLY_ATR typical day's
# ranges under the 50-day, short a rally up to it (a limit); else short a break below the 20-day low × SHORT_BREAK_FACTOR
# (a trigger). Stop: SHORT_STOP_ATR above the 50-day for the rally, one ATR above the entry for the break. Target:
# SHORT_TARGET_R × the risk below the entry. A plan risking more than SHORT_MAX_RISK waits.
SHORT_RALLY_ATR = 1.0; SHORT_STOP_ATR = 0.5; SHORT_BREAK_FACTOR = 0.999; SHORT_TARGET_R = 2.0; SHORT_MAX_RISK = 0.10
SHORT_PICKS = 5   # the Rules account's trend shorts a day at most: the weakest names whose best plan is a short

# Best buys: one combined 0-100 ranking. Each component is 0-100; the total reweights over the ones with data.
BEST_WEIGHTS = {"trend": 0.25, "value": 0.25, "quality": 0.15, "analysts": 0.15, "resilience": 0.10, "news": 0.10}
BEST_MIN_COMPONENTS = 3; BEST_PICKS = 5
VALUE_PARTS = {"pe": 0.5, "peg": 0.5}; PEG_BEST = 1.0; PEG_WORST = 3.0
QUALITY_MARGIN_FULL = 0.25; QUALITY_DEBT_BEST = 50.0; QUALITY_DEBT_WORST = 200.0   # debt/equity as Yahoo gives it (%)
ANALYST_PARTS = {"rating": 0.6, "upside": 0.4}; ANALYST_RATING_BEST = 1.0; ANALYST_RATING_WORST = 3.0
ANALYST_UPSIDE_FULL = 0.30; ANALYST_MIN_COUNT = 3
RESILIENCE_PARTS = {"today": 0.6, "month": 0.4}; RESILIENCE_TODAY_FULL = 0.03; RESILIENCE_MONTH_FULL = 0.15
RET_1M_DAYS = 21

# The Traders tab's risk bands, by a persona's risk_fraction: each holds risk up to its limit, "<" (below) or "<="
# (up to and including). Cautious <1%, Moderate 1-5%, Aggressive 5-10%, Reckless >10%.
TRADER_RISK_BANDS = (
    ("cautious", "Cautious", "<", 0.01),
    ("moderate", "Moderate", "<", 0.05),
    ("aggressive", "Aggressive", "<=", 0.10),
    ("reckless", "Reckless", "<=", float("inf")),
)
TRADER_SHARPE_MIN_DAYS = 5   # daily returns needed before the Sharpe-like ratio shows; fewer is n/a
TRADER_CROWD_SHOWN = 30      # tickers in the Traders crowd view

# Full-day NYSE closures, checked against nyse.com/markets/hours-calendars.
NYSE_HOLIDAYS: frozenset[date] = frozenset(
    date(year, month, day)
    for year, days in {
        2026: [(1, 1), (1, 19), (2, 16), (4, 3), (5, 25), (6, 19), (7, 3), (9, 7), (11, 26), (12, 25)],
        2027: [(1, 1), (1, 18), (2, 15), (3, 26), (5, 31), (6, 18), (7, 5), (9, 6), (11, 25), (12, 24)],
    }.items()
    for month, day in days
)

# NYSE early closes: the regular session ends at 1:00 PM ET (10:00 AM PT) on these days.
NYSE_EARLY_CLOSES: frozenset[date] = frozenset({date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)})
EARLY_CLOSE_ET = time(13, 0)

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
    aliases = raw.get("aliases") or [name]
    if isinstance(aliases, str):
        aliases = [aliases]
    if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
        raise ConfigError(f"{symbol}: aliases must be a list of strings")
    tracks = raw.get("tracks", "")
    if kind == "leveraged" and not tracks:
        raise ConfigError(f"{symbol}: tracks is required for leveraged funds")
    return Ticker(
        symbol=symbol,
        name=name,
        kind=kind,
        news_query=raw.get("news_query") or name,
        aliases=tuple(aliases),
        tracks=tracks,
    )


def load_settings(path: Path | None = None) -> Settings:
    """Read and validate the watchlist; defaults to the one in the home folder."""
    path = path or paths().watchlist
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc

    entries = raw.get("ticker", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ConfigError("each ticker must be a [[ticker]] table (double brackets)")
    tickers = []
    seen = set()
    for index, entry in enumerate(entries, start=1):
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
