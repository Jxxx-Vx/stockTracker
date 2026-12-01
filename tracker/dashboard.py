"""The JSON payloads behind the page's GET /api/* routes (addendum A4, A5).

`dashboard` feeds the header, the Overview and the rankings; `ticker_detail` one ticker's pane on the Trend and
Day trade tabs; `news` the News tab; `accounts_payload` the Accounts tab. Each reads files only and returns plain
dicts ready for strict JSON: NaN and infinity become null (the snapshot keeps a few, such as a trend row's ATR),
and a missing file is never an error, only missing data. Score breakdowns come from scoring's own helpers, never
worked out again here. Times shown to the user are PT; chart times are the PT wall clock (see `chart_time`).
Headlines, analysis and ticker notes stay raw text: the page escapes them.
"""

import shutil
import math
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import Connection

import numpy as np

from tracker import mysize, providers, research, wake
from tracker import settings as user_settings  # the Auto switches; `settings` here is the watchlist
from tracker.accounts import (
    ACCOUNTS,
    account_view,
    connect_readonly,
    day_change,
    equity_series,
    get_note,
    open_symbols,
    started_on,
)
from tracker.config import (
    ANALYSIS_STALE_HOURS,
    DAY_GATE_ATR_FRACTION,
    DAY_GATE_RVOL,
    DAY_POINTS,
    DIP_POINTS,
    PAGE_POLL_SECONDS,
    RET_6M_DAYS,
    SENTIMENT_WINDOW_HOURS,
    STALE_DATA_MINUTES,
    TREND_WEIGHTS,
    ConfigError,
    Paths,
    Settings,
    Ticker,
    load_settings,
    paths,
)
from tracker.events import Event, earnings_events, load_events, merge_events, upcoming
from tracker.market import PT, REGULAR_OPEN, format_pt_time, latest_session_date, previous_close_time, session_at
from tracker.news import Headline, all_news, display_headlines
from tracker.notes import ticker_notes, without_ticker_notes
from tracker.plans import regular_bars, vwap
from tracker.rules_account import TREND_SKIPPED_NOTE
from tracker.scoring import day_gate_checks, day_points, momentum_ranks, trend_checks
from tracker.simulate import market_view
from tracker.snapshot import DAILY_FILE, INTRADAY_FILE, SNAPSHOT_FILE, Loaded, load_snapshot, read_fetch_status

SESSION_WORDS = {"pre": "Pre-market", "regular": "Regular session", "after": "After hours", "closed": "Closed"}
YAHOO_FAILED = "Yahoo didn't respond"  # how fetch's FetchError messages start
NO_DATA = "No data yet."
PLAN_ERROR_BADGE = "No plan (error)"  # a gate-passer whose day plan raised; "Skip" means a poor plan
SIMULATION_NOTE = "The simulation only trades while this PC is on and the server is running."
GATE_PASSES = "Either one is enough, so it counts as in play today."
GATE_FAILS = "Neither is met, so it is quiet today."
CHART_DAYS = RET_6M_DAYS  # six months of daily rows on the charts
NEWS_WINDOW = timedelta(hours=SENTIMENT_WINDOW_HOURS)  # headlines shown: the 72 hours sentiment reads (A14)
AVERAGE_DAYS = {"ma50": 50, "ma200": 200}  # the moving averages drawn, as scoring takes them
DAILY_FIELDS = ("t", "close", *AVERAGE_DAYS)
OHLC = ["open", "high", "low", "close"]
LEVELS = ("prev_close", "open", "high", "low", "last", "vwap")
DAY_PARTS = {"move": "move", "volume": "rvol", "range": "range", "catalyst": "catalyst"}  # shown: day_points key
FRACTION_WORDS = {0.5: "half"}
ACCOUNT_SUMMARY = ("name", "label", "equity", "cash", "total_return", "vs_qqq", "today")
FROM_META = {  # dashboard keys passed straight through from the snapshot's meta, and their value without one
    "mood": None,
    "trend": [],
    "trend_picks": [],
    "best_picks": [],
    "on_deck": [],
    "day": [],
    "day_picks": [],
    "most_in_play": [],
    "trend_plans": {},
    "day_plans": {},
    "dip": [],
    "dip_picks": [],
    "dip_plans": {},
    "discount_plans": {},  # each ranked name's discount ladder, "ok" or the reason it has none
    "discount_picks": [],
    "plan_choice": {},  # each ranked name's best-fitting plan: {"style", "alternates", "note"} (plans.choose_plan)
    "short_plans": {},  # each ranked name's trend short (side "short"), "ok" or the reason it has none
    "short_picks": [],
    "day_short_plans": {},
    "day_short_picks": [],
    "volatility": {},  # each ticker's ATR(14) % of price, its label and risk factor (tracker.regime)
    "errors": [],
}
DIP_PARTS = {  # the dip score's parts as shown, by their DIP_POINTS key
    "oversold": "Drop or oversold depth",
    "long_term": "Long-term strength",
    "news": "News tone",
    "bounce": "Bounce",
}
SNAPSHOT_FILES = (SNAPSHOT_FILE, DAILY_FILE, INTRADAY_FILE)

# The latest snapshot's sparklines and their key (see _sparks). They are most of what a dashboard costs to build,
# and the page asks for one every PAGE_POLL_SECONDS while the snapshot changes every few minutes at most.
_spark_memo: tuple[tuple, dict] = ((), {})


def chart_time(ts: datetime) -> int:
    """Epoch seconds of the PT wall clock read as UTC.

    The chart library has no time zones and labels every time as UTC, so 6:30 AM PT goes in as 6:30 UTC.
    """
    return int(ts.astimezone(PT).replace(tzinfo=timezone.utc).timestamp())


# --- The four payloads ----------------------------------------------------------------


def dashboard(now: datetime) -> dict:
    """Everything the header, the Overview and the rankings need (A4's /api/dashboard).

    When watchlist.toml can't be read, `config_error` says why and the rest comes from the snapshot alone.
    """
    p = paths()
    settings, config_error = _settings()
    snapshot = (p.data, file_stamps(p.data / name for name in SNAPSHOT_FILES))  # stamped before it is read
    loaded = load_snapshot(p.data)
    meta = loaded.meta if loaded else {}
    fetched_at = _fetched_at(meta)
    fetch = read_fetch_status(p.data)
    status = research.read_status(p.data)
    events, event_errors = _events(p, settings, meta, now)
    accounts, accounts_error = [], None
    try:
        with _accounts_db() as conn:
            accounts = [{key: view[key] for key in ACCOUNT_SUMMARY} for view in _account_views(conn, loaded, now)]
    except sqlite3.Error as exc:
        accounts_error = _accounts_error(exc)
    payload = {
        "now": now.isoformat(),
        "fetched_at": meta.get("fetched_at"),
        "session": session_at(now),
        "session_date": meta.get("session_date"),
        "status_line": _status_line(fetched_at, now),
        "banner": _banner(fetched_at, fetch, now),
        **{key: meta.get(key, empty) for key, empty in FROM_META.items()},
        "day_badges": _day_badges(meta),  # the snapshot's, with plan errors told apart from skips
        "dip_panel": _dip_panel(meta, settings),
        "tickers": {t.symbol: {"name": t.name, "kind": t.kind, "tracks": t.tracks} for t in _tickers(settings)},
        "sparks": _sparks(snapshot, loaded, _watchlist(settings, meta)) if loaded else {},
        "events": events,
        "event_errors": event_errors,
        "analysis": _analysis(p, status, now),
        "research": status | {"is_running": research.is_running(p.data, now)},
        "fetch": fetch,
        "accounts": accounts,
        "config_error": config_error,
        "accounts_error": accounts_error,
        "poll_seconds": PAGE_POLL_SECONDS,
        "settings": settings_payload(settings),
    }
    return _strict(payload)


def settings_payload(settings: Settings | None = None) -> dict:
    """The Auto switches, the research provider and model in use (the chosen model, else the provider's default or
    for the Claude Code CLI watchlist.toml's), each provider's readiness and the model suggestions.
    `settings` is the loaded watchlist when the caller has it; None reads it (an unreadable one means the first
    model)."""
    if settings is None:
        settings, _ = _settings()
    configured = settings.research_model if settings is not None else user_settings.MODEL_IDS[0]
    chosen = user_settings.load()
    provider = chosen["research_provider"] or providers.CLI
    default = configured if provider == providers.CLI else providers.default_model(provider)
    rows = providers.status(provider)  # usable or not and why; never a key or URL
    ready = next(row for row in rows if row["id"] == provider)
    return {
        "claude": shutil.which("claude") is not None,  # whether Claude Code is installed
        "research_provider": provider,
        "research_ready": ready["usable"],  # not usable: research is off and its controls say why
        "research_note": f"{ready['label']}: {ready['note']}",
        "providers": rows,
        "auto_research": chosen["auto_research"],
        "auto_refresh": chosen["auto_refresh"],
        "wake_for_market": chosen["wake_for_market"],
        "wake": wake.status(chosen["wake_for_market"]),
        "research_model": chosen["research_model"] or default,
        "models": ready["models"],
        **user_settings.sizing(),  # My position sizing: account_size (None until set), max per stock, risk, scaling
    }


def ticker_detail(symbol: str, now: datetime) -> dict | None:
    """One ticker's detail pane (A4's /api/ticker/<sym>): its rows, plans, charts, score breakdowns, headlines
    and Claude's notes. None unless the symbol is on the watchlist or held in an open position."""
    p = paths()
    settings, _ = _settings()
    loaded = load_snapshot(p.data)
    meta = loaded.meta if loaded else {}
    if symbol not in _watchlist(settings, meta) and not _held(symbol):
        return None
    ticker = next((t for t in _tickers(settings) if t.symbol == symbol), None)
    trend = _row(meta.get("trend", []), symbol)
    day = _row(meta.get("day", []), symbol)
    day_plan = meta.get("day_plans", {}).get(symbol)
    dip = _row(meta.get("dip", []), symbol)
    notes = _notes(p).get(symbol, {})
    key_urls = _key_urls(notes)
    headlines = _headlines(meta, symbol)
    shown, catalysts = [], []
    if ticker is not None:
        shown = display_headlines(headlines, ticker, now - NEWS_WINDOW, key_urls)
        catalysts = display_headlines(headlines, ticker, _catalysts_since(meta, now), key_urls)
    intraday, levels = _session_chart(loaded, symbol, day_plan)
    # Each plan with levels carries "Your position" (tracker.mysize) as plan["mine"].
    plans = mysize.with_positions(
        {
            "trend_plan": meta.get("trend_plans", {}).get(symbol),
            "day_plan": day_plan,
            "dip_plan": meta.get("dip_plans", {}).get(symbol),
            "discount_plan": meta.get("discount_plans", {}).get(symbol),
            "short_plan": meta.get("short_plans", {}).get(symbol),
            "day_short_plan": meta.get("day_short_plans", {}).get(symbol),
        },
        meta, symbol, user_settings.sizing(), mysize.load_stats(),
    )
    payload = {
        "symbol": symbol,
        "name": ticker.name if ticker else symbol,
        "kind": ticker.kind if ticker else None,
        "tracks": ticker.tracks if ticker else "",
        "trend": trend,
        "day": day,
        "trend_plan": plans["trend_plan"],
        "day_plan": plans["day_plan"],
        "badge": _day_badges(meta).get(symbol),
        "daily": [dict(zip(DAILY_FIELDS, row)) for row in _daily_rows(loaded, symbol)],
        "intraday": intraday,
        "levels": levels,
        "best_breakdown": _best_breakdown(trend),
        "trend_breakdown": _trend_breakdown(trend, meta.get("trend", [])),
        "day_breakdown": _day_breakdown(day, ticker, catalysts),
        "headlines": shown,
        "catalysts": catalysts,
        "notes": {"trend": notes.get("trend"), "day": notes.get("day")},
        "dip": dip,
        "dip_plan": plans["dip_plan"],
        "discount_plan": plans["discount_plan"],
        "short_plan": plans["short_plan"],  # the trend short (side "short"), or None
        "day_short_plan": plans["day_short_plan"],
        "plan_choice": meta.get("plan_choice", {}).get(symbol),
        "dip_breakdown": _dip_breakdown(dip),
        "volatility": (meta.get("volatility") or {}).get(symbol),
    }
    return _strict(payload)


def news(symbol: str | None, now: datetime) -> dict:
    """The News tab (A4's /api/news): every ticker's headlines from the last 72 hours, or one ticker's, plus each
    ticker's count for the filter chips. Only headlines that name their ticker (A14); research's key ones are
    flagged."""
    p = paths()
    settings, _ = _settings()
    loaded = load_snapshot(p.data)
    meta = loaded.meta if loaded else {}
    tickers = _tickers(settings)
    notes = _notes(p)
    since = now - NEWS_WINDOW
    headlines = {t.symbol: _headlines(meta, t.symbol) for t in tickers}
    key_urls = {t.symbol: _key_urls(notes.get(t.symbol, {})) for t in tickers}
    by_ticker = {t.symbol: display_headlines(headlines[t.symbol], t, since, key_urls[t.symbol]) for t in tickers}
    if symbol is None:
        rows = all_news(headlines, tickers, since, key_urls)
    else:
        rows = [row | {"tickers": [symbol]} for row in by_ticker.get(symbol, [])]
    return _strict({"rows": rows, "counts": {s: len(found) for s, found in by_ticker.items()}, "symbol": symbol})


def accounts_payload(now: datetime) -> dict:
    """The Accounts tab (A4's /api/accounts): both accounts in full, the equity chart, what became of the last
    research run's orders and the Rules account's Risk-off note. Before the accounts start, `accounts` is [];
    when the database can't be read, it is [] too and `error` says why."""
    p = paths()
    loaded = load_snapshot(p.data)
    views, started, equity, skipped, error = [], None, [], None, None
    try:
        with _accounts_db() as conn:
            views = _account_views(conn, loaded, now)
            started = started_on(conn) if views else None
            equity = equity_series(conn) if views else []
            skipped = get_note(conn, TREND_SKIPPED_NOTE) if conn is not None else None
    except sqlite3.Error as exc:
        views, started, equity, skipped, error = [], None, [], None, _accounts_error(exc)
    return _strict({
        "started_on": started,
        "accounts": views,
        "equity": equity,
        "research_orders": research.read_status(p.data)["orders"],  # dropped entries stay untrusted text
        "trend_skipped": skipped or None,  # the loop clears it to "" on any mood but Risk-off
        "note": SIMULATION_NOTE,
        "error": error,
    })


# --- Reading the files ----------------------------------------------------------------


def file_stamps(files: Iterable[Path]) -> tuple:
    """Each file's modification time and size, None for one that is missing: a file written again gets a new
    stamp, so a cache keyed on the stamps (taken before the files are read) is never older than the files."""
    stamps = []
    for path in files:
        try:
            info = path.stat()
        except FileNotFoundError:
            stamps.append(None)
        else:
            stamps.append((info.st_mtime_ns, info.st_size))
    return tuple(stamps)


def _settings() -> tuple[Settings | None, str | None]:
    """The watchlist settings, or None and the reason when watchlist.toml can't be read."""
    try:
        return load_settings(), None
    except ConfigError as exc:
        return None, str(exc)


def _tickers(settings: Settings | None) -> tuple[Ticker, ...]:
    return settings.tickers if settings else ()


def _watchlist(settings: Settings | None, meta: dict) -> list[str]:
    """The watchlist's symbols; without readable settings, the ones the snapshot scored."""
    if settings is not None:
        return [t.symbol for t in settings.tickers]
    return [row["symbol"] for row in meta.get("trend", [])]


def _row(rows: list[dict], symbol: str) -> dict | None:
    return next((row for row in rows if row["symbol"] == symbol), None)


def _fetched_at(meta: dict) -> datetime | None:
    return datetime.fromisoformat(meta["fetched_at"]) if meta.get("fetched_at") else None


def _headlines(meta: dict, symbol: str) -> list[Headline]:
    """A symbol's headlines as the snapshot saved them."""
    return [
        Headline(**raw | {"published": datetime.fromisoformat(raw["published"])})
        for raw in meta.get("headlines", {}).get(symbol, [])
    ]


def _notes(p: Paths) -> dict[str, dict]:
    """Claude's per-ticker notes from analysis.md; none before there is one."""
    try:
        return ticker_notes(p.analysis.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _key_urls(notes: dict) -> list[str]:
    """The URLs of a ticker note's key headlines: snapshot headlines are flagged key by URL, not by title."""
    return [link["url"] for link in notes.get("key", [])]


@contextmanager
def _accounts_db() -> Iterator[Connection | None]:
    """A read-only connection to the accounts (None before the database exists), always closed afterwards."""
    conn = connect_readonly()
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def _accounts_error(exc: sqlite3.Error) -> str:
    """What the page says when data/accounts.db can't be read."""
    return f"The accounts database can't be read: {exc}"


def _held(symbol: str) -> bool:
    """Whether either account has an open position in the symbol; False when the accounts can't be read."""
    try:
        with _accounts_db() as conn:
            return conn is not None and symbol in open_symbols(conn)
    except sqlite3.Error:
        return False


def _account_views(conn: Connection | None, loaded: Loaded | None, now: datetime) -> list[dict]:
    """Both accounts as account_view gives them, at the snapshot's latest prices, each with `today`: its change
    over the latest session (see day_change); [] before they start."""
    if conn is None or started_on(conn) is None:
        return []
    prices = market_view(loaded, now).prices if loaded else {}
    series = equity_series(conn)
    views = [account_view(conn, name, prices, now) for name in ACCOUNTS]
    return [view | {"today": day_change(series, view["name"], view["equity"], now)} for view in views]


# --- The header -------------------------------------------------------------------------


def _day_label(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def _clock(moment: datetime, now: datetime) -> str:
    """A PT time as shown, with the day in front when it isn't today: "8:55 AM" or "Wed Nov 18, 8:55 AM"."""
    day = moment.astimezone(PT).date()
    time = format_pt_time(moment)
    return time if day == now.astimezone(PT).date() else f"{_day_label(day)}, {time}"


def _status_line(fetched_at: datetime | None, now: datetime) -> str:
    """The header's line, e.g. "Data as of 2:11 PM PT · After hours · Thu Nov 19": the data's time, the session
    now and today's date."""
    data = f"Data as of {_clock(fetched_at, now)} PT" if fetched_at else NO_DATA.rstrip(".")
    return f"{data} · {SESSION_WORDS[session_at(now)]} · {_day_label(now.astimezone(PT).date())}"


def _age_words(age: timedelta) -> str:
    """An age past STALE_DATA_MINUTES in words: "20 minutes", "3 hours" or "2 days"."""
    minutes = int(age.total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} minutes"
    if minutes < 48 * 60:
        return f"{minutes // 60} hours"
    return f"{minutes // (24 * 60)} days"


def _banner(fetched_at: datetime | None, fetch: dict, now: datetime) -> str | None:
    """The failed-fetch or stale-data warning, worded as in the original spec §9; None while the data is fresh."""
    if fetch["ok"] is False:
        tried = _clock(datetime.fromisoformat(fetch["last_attempt"]), now)
        message = (fetch["message"] or "The last refresh failed").rstrip(".")
        problem = f"{YAHOO_FAILED} at {tried}." if message.startswith(YAHOO_FAILED) else f"{message}. Tried at {tried}."
        return f"{problem} Showing data from {_clock(fetched_at, now)}." if fetched_at else f"{problem} {NO_DATA}"
    if fetched_at is None:
        return NO_DATA
    if session_at(now) != "closed" and now - fetched_at > timedelta(minutes=STALE_DATA_MINUTES):
        return f"Data is {_age_words(now - fetched_at)} old."
    return None


def _day_badges(meta: dict) -> dict[str, str]:
    """The snapshot's day badges, except that a gate-passer whose day plan raised (fetch leaves it out of
    day_plans) is marked PLAN_ERROR_BADGE rather than "Skip"."""
    badges = dict(meta.get("day_badges", {}))
    plans = meta.get("day_plans", {})
    for row in meta.get("day", []):
        if row["status"] == "ranked" and row["passes_gate"] and row["symbol"] not in plans:
            badges[row["symbol"]] = PLAN_ERROR_BADGE
    return badges


# --- Overview panels --------------------------------------------------------------------


def _events(p: Paths, settings: Settings | None, meta: dict, now: datetime) -> tuple[list[dict], list[str]]:
    """The "Coming up" list (hand-kept, research and Yahoo earnings dates) and a line per skipped file entry."""
    manual, manual_errors = load_events(p.events, "events.toml")
    found, found_errors = load_events(p.data / research.EVENTS_FILE, research.EVENTS_FILE)
    dates = {symbol: [date.fromisoformat(d) for d in days] for symbol, days in meta.get("earnings", {}).items()}
    names = {t.symbol: t.name for t in _tickers(settings)}
    events = upcoming(merge_events(manual, found, earnings_events(dates, names)), now.astimezone(PT).date())
    return [_event(event) for event in events], manual_errors + found_errors


def _event(event: Event) -> dict:
    shown = asdict(event)
    del shown["sort_key"]
    return shown


def _analysis(p: Paths, status: dict, now: datetime) -> dict:
    """Claude's take without its ticker notes (those show in each ticker's pane), when it was written, and
    whether that is over ANALYSIS_STALE_HOURS ago."""
    try:
        text = p.analysis.read_text(encoding="utf-8")
        modified = datetime.fromtimestamp(p.analysis.stat().st_mtime, PT)
    except FileNotFoundError:
        return {"markdown": None, "updated_at": None, "stale": False, "exists": False}
    # The last run's finish when that run wrote it; else (a failed or running run) the file's own time.
    finished = status["finished_at"] if status["state"] == "done" else None
    updated = datetime.fromisoformat(finished) if finished else modified
    return {
        "markdown": without_ticker_notes(text),
        "updated_at": updated.isoformat(),
        "stale": now - updated > timedelta(hours=ANALYSIS_STALE_HOURS),
        "exists": True,
    }


def _dip_panel(meta: dict, settings: Settings | None) -> list[dict]:
    """The Overview's "Dip buys": one row per dip pick, in order, with its scores and its dip plan's line."""
    names = {t.symbol: t.name for t in _tickers(settings)}
    rows = []
    for symbol in meta.get("dip_picks", []):
        dip = _row(meta.get("dip", []), symbol) or {}
        trend = _row(meta.get("trend", []), symbol) or {}
        day = _row(meta.get("day", []), symbol) or {}
        plan = meta.get("dip_plans", {}).get(symbol) or {}
        rows.append({
            "symbol": symbol,
            "name": names.get(symbol, symbol),
            "price": trend.get("price"),
            "move": day.get("move"),
            "score": dip.get("score"),
            "reason": dip.get("reason"),
            "tag": dip.get("tag"),
            "line": plan.get("line"),
            "status": plan.get("status"),
            "for_next_session": plan.get("for_next_session"),
        })
    return rows


# --- Charts -----------------------------------------------------------------------------


def _daily_rows(loaded: Loaded | None, symbol: str) -> list[list]:
    """The last CHART_DAYS daily rows as [ISO date, close, ma50, ma200], each average over the full history.

    Adjusted closes, the series the trend score and its averages are worked out from.
    """
    if loaded is None:
        return []
    closes = loaded.daily_for(symbol)["adj_close"].dropna()
    averages = [closes.rolling(days).mean() for days in AVERAGE_DAYS.values()]
    rows = zip(closes.index, closes, *averages)
    return [[day.strftime("%Y-%m-%d"), *values] for day, *values in list(rows)[-CHART_DAYS:]]


def _prev_close(loaded: Loaded, symbol: str, session: date) -> float | None:
    """The last daily close dated before `session`."""
    daily = loaded.daily_for(symbol)
    closes = daily["close"][daily.index.date < session].dropna()
    return float(closes.iloc[-1]) if len(closes) else None


def _sparks(snapshot: tuple, loaded: Loaded, symbols: list[str]) -> dict:
    """Each symbol's sparklines, worked out once per snapshot and list of symbols.

    `snapshot` is the data folder and its snapshot files' stamps, taken before `loaded` was read. A snapshot
    written in between is then kept under the older stamps, so the next call works it out again rather than
    ever serving older sparklines for a newer snapshot.
    """
    global _spark_memo
    key = (*snapshot, tuple(symbols))
    if _spark_memo[0] != key:
        _spark_memo = (key, {symbol: _spark(loaded, symbol) for symbol in symbols})
    return _spark_memo[1]


def _spark(loaded: Loaded, symbol: str) -> dict:
    """A watchlist row's sparklines: six months of daily closes with both averages, and the latest session's
    5-minute closes (pre-market and after hours included) against the close before it."""
    closes = loaded.intraday_for(symbol)["close"].dropna().sort_index()
    session = closes.index[-1].date() if len(closes) else None
    latest = closes[closes.index.date == session]
    return {
        "daily": _daily_rows(loaded, symbol),
        "intraday": [[chart_time(ts), close] for ts, close in latest.items()],
        "prev_close": _prev_close(loaded, symbol, session) if session else None,
    }


def _session_chart(loaded: Loaded | None, symbol: str, day_plan: dict | None) -> tuple[list[dict], dict]:
    """The plan session's 5-minute bars, pre-market and after hours included, and that session's key levels.

    Each bar carries the running VWAP of the regular-session bars so far: None before the open, the session's
    VWAP after the close. Open, high, low and VWAP come from the regular session, `last` is the session's latest
    close and `prev_close` the daily close before it. Without a plan session, the latest session in the bars.
    """
    levels = dict.fromkeys(LEVELS)
    if loaded is None:
        return [], levels
    bars = loaded.intraday_for(symbol).dropna(subset=OHLC).sort_index()
    planned = (day_plan or {}).get("inputs", {}).get("session")
    session = date.fromisoformat(planned) if planned else (bars.index[-1].date() if len(bars) else None)
    if session is None:
        return [], levels
    bars = bars[bars.index.date == session]
    regular = regular_bars(bars, session)
    running = {ts: vwap(regular.iloc[: i + 1]) for i, ts in enumerate(regular.index)}
    session_vwap = vwap(regular)
    before_open = bars.index.time < REGULAR_OPEN
    rows = [
        {
            "t": chart_time(ts),
            **{column: getattr(bar, column) for column in OHLC},
            "vwap": running.get(ts, None if early else session_vwap),  # outside the regular session: before or after
        }
        for ts, early, bar in zip(bars.index, before_open, bars.itertuples(index=False))
    ]
    levels["prev_close"] = _prev_close(loaded, symbol, session)
    if len(bars):
        levels["last"] = bars["close"].iloc[-1]
    if len(regular):
        levels |= {
            "open": regular["open"].iloc[0],
            "high": regular["high"].max(),
            "low": regular["low"].min(),
            "vwap": session_vwap,
        }
    return rows, levels


# --- Score breakdowns -------------------------------------------------------------------


def _trend_breakdown(row: dict | None, rows: list[dict]) -> dict | None:
    """The trend score taken apart, for a ranked row: the weighted sum, the four trend checks
    (scoring.trend_checks), the momentum rank among the ranked names (scoring.momentum_ranks), strength vs the
    Nasdaq, sentiment, and how far the price is from the 200-day."""
    if row is None or row["status"] != "ranked":
        return None
    ranked = {r["symbol"]: r["avg_return"] for r in rows if r["status"] == "ranked"}
    parts = " + ".join(f"{weight:.2f} × {round(row[part])}" for part, weight in TREND_WEIGHTS.items())
    return {
        "formula": f"{parts} = {round(row['total'])}",
        "checks": [
            {"label": label, "ok": points == most, "points": points, "of": most}
            for label, points, most in trend_checks(row["price"], row["ma50"], row["ma200"])
        ],
        "momentum": {
            "ret_3m": row["ret_3m"],
            "ret_6m": row["ret_6m"],
            "rank": momentum_ranks(ranked)[row["symbol"]],  # 1 = best: "rank 1 of 17"
            "of": len(ranked),
        },
        "strength": {"stock": row["avg_return"], "nasdaq": row["bench_avg"], "gap": row["excess"],
                     "points": row["strength"]},
        "sentiment": {"count": row["headline_count"], "word": row["news_word"], "points": row["sentiment"]},
        "need": {"pct": row["ma200"] / row["price"] - 1, "ma200": row["ma200"]},
    }


def _best_breakdown(row: dict | None) -> dict | None:
    """The Best buys score taken apart (bestbuys.combine's own numbers), for a row that has one: the total, the
    note on missing parts, each component with its weight, share, points and reasons, and the sum as a formula."""
    best = (row or {}).get("best")
    if not best:
        return None
    used = [c for c in best["components"] if c.get("points") is not None]
    formula = None
    if best.get("total") is not None and used:
        parts = " + ".join(f"{c['share']:.2f} × {round(c['score'])}" for c in used)
        formula = f"{parts} = {round(best['total'])}"
    return best | {"formula": formula}


def _day_breakdown(row: dict | None, ticker: Ticker | None, catalysts: list[dict]) -> dict | None:
    """The in-play score taken apart, for a ranked row: why it is in play, each part's points
    (scoring.day_points, its "rvol" shown as "volume") and the gate's two tests (scoring.day_gate_checks)."""
    if row is None or row["status"] != "ranked":
        return None
    move, rvol, atr_pct = row["move"], row["rvol"], row["atr_pct"]
    earned = day_points(move, rvol, atr_pct, row["catalyst"])
    move_ok, volume_ok = day_gate_checks(move, rvol, atr_pct)
    fraction = FRACTION_WORDS.get(DAY_GATE_ATR_FRACTION, f"{DAY_GATE_ATR_FRACTION:g}×")
    volume = "unknown" if rvol is None else f"{rvol:.1f}×" + (" (yesterday)" if row["rvol_from_yesterday"] else "")
    return {
        "why": _why(row, ticker, catalysts),
        "points": {part: {"got": earned[key], "of": DAY_POINTS[key]} for part, key in DAY_PARTS.items()},
        "gate": {
            "move_ok": move_ok,
            "volume_ok": volume_ok,
            "passes": row["passes_gate"],
            "move_text": f"Moved at least {fraction} its typical range: "
            f"{abs(move):.1%} vs {DAY_GATE_ATR_FRACTION * atr_pct:.1%} needed",
            "volume_text": f"Volume at least {DAY_GATE_RVOL:g}× normal: {volume}",
            "text": GATE_PASSES if row["passes_gate"] else GATE_FAILS,
        },
    }


def _dip_breakdown(row: dict | None) -> dict | None:
    """The dip score taken apart (A21), for a symbol with a dip reading: the sum, each part's points out of its
    most, and the four checks."""
    if row is None:
        return None
    points = row.get("points") or {}
    parts = " + ".join(f"{round(points[key], 1):g}" for key in DIP_PARTS if key in points)
    score = row.get("score")
    return {
        "formula": f"{parts} = {score:.0f}" if parts and score is not None else None,
        "points": [{"label": label, "got": points.get(key), "of": DIP_POINTS[key]} for key, label in DIP_PARTS.items()],
        "checks": row["checks"],
        "qualifies": row["qualifies"],
        "tag": row.get("tag", ""),
        "reason": row["reason"],
    }


def _why(row: dict, ticker: Ticker | None, catalysts: list[dict]) -> str:
    """Why a ticker is (or isn't) in play, in plain English from its numbers (A5); a leveraged fund adds the
    daily-reset warning."""
    size = f"{abs(row['move']):.1%}"
    if size == f"{0:.1%}":
        moved = f"{row['symbol']} is flat"
    else:
        moved = f"{row['symbol']} is {'up' if row['move'] > 0 else 'down'} {size}"
    rvol = row["rvol"]
    if rvol is None:
        first = f"{moved}."
    elif row["rvol_from_yesterday"]:
        first = f"{moved}, after {rvol:.1f}× its usual volume yesterday."
    else:
        first = f"{moved} on {rvol:.1f}× its usual volume."
    second = f"It typically moves {row['atr_pct']:.1%} a day"
    if not row["catalyst"]:
        second += "."
    elif catalysts:  # the same headlines that made the catalyst: naming it since the previous close
        second += ", and fresh news names it."
    else:
        second += ", and its earnings date falls on this session or the last."
    sentences = [first, second]
    if ticker is not None and ticker.kind == "leveraged":
        sentences.append(f"It is a {ticker.tracks} fund that resets daily, so it is for same-day trades only.")
    return " ".join(sentences)


def _catalysts_since(meta: dict, now: datetime) -> datetime:
    """The previous close before the snapshot's session: headlines since then count as the day's catalysts."""
    stamp = meta.get("session_date")
    return previous_close_time(date.fromisoformat(stamp) if stamp else latest_session_date(now))


# --- Strict JSON --------------------------------------------------------------------------


def _strict(value):
    """`value` ready for strict JSON: NaN and infinity become None, dates ISO strings, tuples lists, and NumPy
    scalars plain Python ones."""
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, dict):
        return {key: _strict(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_strict(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, date):  # datetimes too
        return value.isoformat()
    return value
