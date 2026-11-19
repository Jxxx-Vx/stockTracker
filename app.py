"""The Streamlit page: picks first, then Claude's analysis, upcoming events and the rest of the watchlist."""

import os
import re
from datetime import date, datetime
from pathlib import Path

import streamlit as st

from tracker import charts, fetch, research
from tracker.config import (
    ANALYSIS_STALE_HOURS,
    EVENTS_WINDOW_DAYS,
    PRICE_REFRESH_SECONDS,
    RESEARCH_POLL_SECONDS,
    STALE_DATA_MINUTES,
    ConfigError,
    Paths,
    Settings,
    Ticker,
    load_settings,
    paths,
)
from tracker.events import Event, earnings_events, load_events, merge_events, upcoming
from tracker.market import PT, Session, format_pt_time, session_at
from tracker.snapshot import SNAPSHOT_FILE, Loaded, load_snapshot, read_fetch_status

SESSION_LABELS = {"pre": "Pre-market", "regular": "Market open", "after": "After hours", "closed": "Market closed"}
PICK_HEADLINES = 3
REST_HEADLINES = 8
# How long after the button is pressed the research process is given to take its lock.
RESEARCH_START_GRACE_SECONDS = 30
YAHOO_FAILED = "Yahoo didn't respond"

# --- Text helpers ------------------------------------------------------------------


def md(text: str) -> str:
    """Text from data made safe for Markdown: a "$" pair would turn into maths, "[" into a link, and so on."""
    return re.sub(r"([\\`*_\[\]$~<>])", r"\\\1", text)


def link_target(url: str) -> str:
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def age(then: datetime, now: datetime) -> str:
    """How long ago, compactly: "12m", "3h" or "2d"."""
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)}m"
    if minutes < 24 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // (24 * 60)}d"


def day_label(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def clock(moment: datetime, now: datetime) -> str:
    """The PT time, with the day in front when it is not today."""
    moment = moment.astimezone(PT)
    time = format_pt_time(moment)
    return time if moment.date() == now.astimezone(PT).date() else f"{day_label(moment.date())}, {time}"


# --- Fetching and loading ----------------------------------------------------------


def offline() -> bool:
    return os.environ.get("STOCKTRACKER_OFFLINE") == "1"


def refresh(force: bool = False) -> None:
    if not offline():
        st.session_state["refresh_tried_at"] = datetime.now(PT)
        fetch.refresh(force=force)


def refresh_due(data_dir: Path, now: datetime) -> bool:
    """Whether to fetch unasked: there is no snapshot yet, or a session is on and the last try is old enough.

    A snapshot is never newer than the last attempt, and waiting on the attempt rather than on the snapshot
    keeps a failing Yahoo from being retried on every rerun. This page's own last try counts as well, in case
    the fetch could not even record its attempt.
    """
    if offline():
        return False
    recorded = read_fetch_status(data_dir)["last_attempt"]
    attempts = [datetime.fromisoformat(recorded)] if recorded else []
    attempts += [st.session_state["refresh_tried_at"]] if "refresh_tried_at" in st.session_state else []
    if any((now - attempt).total_seconds() < PRICE_REFRESH_SECONDS for attempt in attempts):
        return False
    return session_at(now) != "closed" or not (data_dir / SNAPSHOT_FILE).exists()


@st.cache_data(show_spinner=False, max_entries=1)
def cached_snapshot(data_dir: str, modified_ns: int) -> Loaded | None:
    return load_snapshot(Path(data_dir))


def current_snapshot(data_dir: Path) -> Loaded | None:
    """The snapshot on disk, re-read only when snapshot.json has changed."""
    try:
        modified_ns = (data_dir / SNAPSHOT_FILE).stat().st_mtime_ns
    except FileNotFoundError:
        return None
    return cached_snapshot(str(data_dir), modified_ns)


# --- Sections ----------------------------------------------------------------------


def show_stale_banner(data_dir: Path, fetched_at: datetime | None, now: datetime, session: Session) -> None:
    status = read_fetch_status(data_dir)
    if status["ok"] is False:
        tried_at = clock(datetime.fromisoformat(status["last_attempt"]), now)
        message = status["message"] or ""
        yahoo = message.startswith(YAHOO_FAILED)
        problem = f"{YAHOO_FAILED} at {tried_at}." if yahoo else f"{message}. Tried at {tried_at}."
        showing = f" Showing data from {clock(fetched_at, now)}." if fetched_at else ""
        st.warning(problem + showing)
    elif fetched_at and session != "closed" and (now - fetched_at).total_seconds() > STALE_DATA_MINUTES * 60:
        st.warning(f"These prices are {age(fetched_at, now)} old.")


def show_chart(chart) -> None:
    if chart is not None:
        st.altair_chart(chart, use_container_width=True)


def show_headlines(meta: dict, symbol: str, limit: int, now: datetime) -> None:
    headlines = [h | {"published": datetime.fromisoformat(h["published"])} for h in meta["headlines"].get(symbol, [])]
    for h in sorted(headlines, key=lambda h: h["published"], reverse=True)[:limit]:
        st.markdown(
            f"· [{md(h['title'])}]({link_target(h['url'])}) ({md(h['source'])}, {age(h['published'], now)})"
        )


def show_pick(n: int, ticker: Ticker, price: float, score: float, reason: str, flags: list[str]) -> None:
    st.markdown(f"**{n}  {ticker.symbol}** {md(ticker.name)}  \\${price:,.2f}  · score {score:.0f}")
    st.markdown(md(reason))
    for flag in flags:
        st.caption(f"⚠ {md(flag)}")


def show_trend_picks(loaded: Loaded, tickers: dict[str, Ticker], now: datetime) -> None:
    st.markdown("### Trend picks · hold weeks–months")
    results = {r["symbol"]: r for r in loaded.meta["trend"]}
    picks = [results[s] for s in loaded.meta["trend_picks"] if s in tickers]
    if not picks:
        st.caption("No stock on your list passes the trend filter today.")
    for n, r in enumerate(picks, start=1):
        show_pick(n, tickers[r["symbol"]], r["price"], r["total"], r["reason"], r["flags"])
        show_chart(charts.trend_chart(loaded.daily_for(r["symbol"])))
        show_headlines(loaded.meta, r["symbol"], PICK_HEADLINES, now)


def show_day_picks(loaded: Loaded, tickers: dict[str, Ticker], now: datetime, session: Session) -> None:
    st.markdown("### Day-trade picks · today")
    session_date = date.fromisoformat(loaded.meta["session_date"])
    if "closed" in (session, loaded.meta["session"]):
        st.caption(f"From {day_label(session_date)} session")
    results = {r["symbol"]: r for r in loaded.meta["day"]}
    picks = [results[s] for s in loaded.meta["day_picks"] if s in tickers]
    if not picks:
        st.caption("Nothing on your list is moving much today.")
    for n, r in enumerate(picks, start=1):
        show_pick(n, tickers[r["symbol"]], r["price"], r["score"], r["reason"], [])
        show_chart(charts.day_chart(loaded.intraday_for(r["symbol"]), session_date, r["prev_close"]))
        show_headlines(loaded.meta, r["symbol"], PICK_HEADLINES, now)


def analysis_updated(p: Paths, status: dict) -> datetime:
    """When the analysis on show was written: the last good run's finish, else the file's own time."""
    if status["state"] == "done" and status["finished_at"]:
        return datetime.fromisoformat(status["finished_at"])
    return datetime.fromtimestamp(p.analysis.stat().st_mtime, PT)


def research_running(data_dir: Path) -> bool:
    """A run holds the lock, or the button was pressed so recently that the run may not have taken it yet."""
    now = datetime.now(PT)
    launched = st.session_state.get("research_launched_at")
    starting = launched is not None and (now - launched).total_seconds() < RESEARCH_START_GRACE_SECONDS
    return starting or research.is_running(data_dir, now)


def research_running_since(data_dir: Path) -> datetime:
    try:
        return datetime.fromtimestamp((data_dir / research.LOCK_FILE).stat().st_mtime, PT)
    except FileNotFoundError:
        return st.session_state.get("research_launched_at") or datetime.now(PT)


def show_analysis(p: Paths, now: datetime) -> None:
    running = research_running(p.data)
    status = research.read_status(p.data)
    try:
        text = p.analysis.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = None

    heading, button = st.columns([6, 1], vertical_alignment="bottom")
    heading.markdown("### Claude's take")
    if button.button("Refresh analysis", disabled=running):
        research.launch_background()
        st.session_state["research_launched_at"] = datetime.now(PT)
        st.rerun()

    if text is not None:
        updated = analysis_updated(p, status)
        took = status["duration_seconds"]
        last_run = f" · last run took {max(round(took / 60), 1)} min" if took is not None else ""
        st.caption(f"Updated {age(updated, now)} ago{last_run}")
    if running:
        st.caption(f"Research running since {format_pt_time(research_running_since(p.data))}")
    elif status["state"] == "failed":
        st.error(status["message"])

    @st.fragment(run_every=RESEARCH_POLL_SECONDS if running else None)
    def poll_research() -> None:
        if research_running(p.data) != running:
            st.rerun(scope="app")

    poll_research()

    if text is None:
        st.info("No analysis yet. Press Refresh analysis.")
        return
    days_old = int((now - updated).total_seconds() // (24 * 3600))
    if days_old >= 2:
        st.warning(f"This analysis is {days_old} days old. The numbers have moved since.")
    elif (now - updated).total_seconds() >= ANALYSIS_STALE_HOURS * 3600:
        st.warning("This analysis is from yesterday. The numbers have moved since.")
    st.markdown(text)


def event_line(event: Event) -> str:
    parts = [day_label(event.day)]
    if event.time_label:
        parts.append(event.time_label)
    parts.append(md(event.title))
    if event.kind == "earnings":
        parts += [", ".join(event.tickers)] if event.tickers else []
        parts.append("confirmed" if event.confirmed and not event.estimated else "est.")
    else:
        parts += [event.kind, event.impact]
        parts += [", ".join(event.tickers)] if event.tickers else []
        parts += [] if event.confirmed else ["unconfirmed"]
    return " · ".join(parts)


def show_events(p: Paths, settings: Settings, meta: dict, now: datetime) -> None:
    st.markdown(f"### Coming up · next {EVENTS_WINDOW_DAYS} days (times PT)")
    manual, manual_errors = load_events(p.events, "events.toml")
    found, found_errors = load_events(p.data / research.EVENTS_FILE, research.EVENTS_FILE)
    earnings_dates = {s: [date.fromisoformat(d) for d in days] for s, days in meta.get("earnings", {}).items()}
    names = {t.symbol: t.name for t in settings.tickers}
    events = upcoming(merge_events(manual, found, earnings_events(earnings_dates, names)), now.date())
    if not events:
        st.caption(f"Nothing scheduled in the next {EVENTS_WINDOW_DAYS} days.")
    for event in events:
        st.markdown(event_line(event))
    for error in manual_errors + found_errors:
        st.caption(md(error))


def rest_label(ticker: Ticker, trend: dict | None, day: dict | None) -> str:
    trend_status = trend["status"] if trend else "no_data"
    tracks = f" ({ticker.tracks})" if ticker.tracks else ""
    if ticker.kind == "leveraged":
        status = f"no data{tracks}" if day is None or day["status"] == "no_data" else f"day-trade only{tracks}"
    elif trend_status == "ranked":
        status = f"trend {trend['total']:.0f} · {trend['reason']}"
    elif trend_status == "too_new":
        status = "too new to rank"
    else:
        status = "no data"
    price = (day or {}).get("price") or (trend or {}).get("price")
    move = (day or {}).get("move")
    figures = ([f"\\${price:,.2f}"] if price is not None else []) + ([f"{move:+.1%}"] if move is not None else [])
    return "  ".join([ticker.symbol, *figures, f"· {md(status)}"])


def show_rest(loaded: Loaded, settings: Settings, now: datetime) -> None:
    st.markdown("### Rest of watchlist")
    meta = loaded.meta
    trend = {r["symbol"]: r for r in meta["trend"]}
    day = {r["symbol"]: r for r in meta["day"]}
    picked = set(meta["trend_picks"]) | set(meta["day_picks"])
    session_date = date.fromisoformat(meta["session_date"])
    for ticker in settings.tickers:
        symbol = ticker.symbol
        if symbol in picked:
            continue
        with st.expander(rest_label(ticker, trend.get(symbol), day.get(symbol))):
            if ticker.kind == "leveraged":
                prev_close = day.get(symbol, {}).get("prev_close")
                show_chart(charts.day_chart(loaded.intraday_for(symbol), session_date, prev_close))
            else:
                show_chart(charts.trend_chart(loaded.daily_for(symbol)))
            show_headlines(meta, symbol, REST_HEADLINES, now)


# --- The page ----------------------------------------------------------------------

st.set_page_config(page_title="Stock Tracker", layout="wide")

try:
    settings = load_settings()
except ConfigError as err:
    st.error(f"watchlist.toml: {err}")
    st.stop()

p = paths()
now = datetime.now(PT)
session = session_at(now)

title, as_of, refresh_button = st.columns([3, 4, 1], vertical_alignment="bottom")
title.title("Stock Tracker")
if refresh_button.button("Refresh now"):
    with st.spinner("Fetching prices and news…"):
        refresh(force=True)
    st.rerun()
if refresh_due(p.data, now):
    with st.spinner("Fetching prices and news…"):
        refresh()

loaded = current_snapshot(p.data)
fetched_at = datetime.fromisoformat(loaded.meta["fetched_at"]) if loaded else None
if fetched_at:
    as_of.markdown(f"Data as of {clock(fetched_at, now)} PT · {SESSION_LABELS[session]}")
else:
    as_of.markdown(SESSION_LABELS[session])
show_stale_banner(p.data, fetched_at, now, session)


@st.fragment(run_every=None if offline() else PRICE_REFRESH_SECONDS)
def auto_refresh() -> None:
    """Keeps an open page current: fetches when one is due, and redraws when the session changes."""
    current = datetime.now(PT)
    if refresh_due(p.data, current):
        refresh()
        st.rerun(scope="app")
    if session_at(current) != session:
        st.rerun(scope="app")


auto_refresh()

if loaded is None:
    st.info("No data yet. Press Refresh now.")
else:
    tickers = {t.symbol: t for t in settings.tickers}
    if loaded.meta["errors"]:
        st.caption("⚠ " + md(" · ".join(loaded.meta["errors"])))
    trend_column, day_column = st.columns(2, gap="large")
    with trend_column:
        show_trend_picks(loaded, tickers, now)
    with day_column:
        show_day_picks(loaded, tickers, now, session)

st.divider()
show_analysis(p, now)
st.divider()
show_events(p, settings, loaded.meta if loaded else {}, now)
if loaded is not None:
    st.divider()
    show_rest(loaded, settings, now)
