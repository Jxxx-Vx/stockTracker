"""The research run: an AI rewrites the analysis and decides the Claude account's orders.

Who writes it is the chosen provider (tracker.providers): Claude Code headless, sandboxed, writes the three .next
files itself; an API provider (OpenAI, Gemini, Anthropic, an OpenAI-compatible endpoint) replies once and this
module writes the .next files from its reply. Everything after that (checks, promotion, orders, journal, status)
is the same for both.

A bad run changes nothing: the old analysis and events stay, and so do the Claude account's orders. The run never
writes the accounts database; it hands validated orders to the server's loop in data/orders.pending.json.
"""

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from tracker import fetch, journal, providers
from tracker.providers import output as provider_output
from tracker.providers.http import Post, ProviderError
from tracker.providers.http import post as http_post
from tracker import settings as user_settings  # the page's switches and model; `settings` is the watchlist's
from tracker.accounts import DB_FILE, STYLES, account_view, connect_readonly
from tracker.config import (
    ACCOUNT_START_CASH,
    CLAUDE_TRADES_IN_PROMPT,
    DIP_TIME_STOP_DAYS,
    MIN_ANALYSIS_CHARS,
    RESEARCH_DEFAULT_TIMEOUT_MINUTES,
    RESEARCH_LOCK_STALE_EXTRA_MINUTES,
    RESEARCH_REFRESH_IF_OLDER_MINUTES,
    ROOT,
    Paths,
    Settings,
    load_settings,
    paths,
)
from tracker.bestbuys import big_dollars, dollars, signed_pct
from tracker.events import Event, earnings_events, load_events, merge_events, parse_events_toml, upcoming
from tracker.market import ET, PT, is_trading_day
from tracker.mood import NO_DATA_LINE
from tracker.notes import DAY_NOTES_HEADING, TICKER_NOTES_HEADING
from tracker.orders import (
    ACCOUNT,
    BAD_FILE,
    TOO_MANY,
    orders_session_date,
    parse_orders_text,
    validate_orders,
    write_pending,
)
from tracker.plans import money
from tracker.simulate import market_view
from tracker.snapshot import Loaded, atomic_write_text, load_snapshot, replace_with_retry

REQUIRED_HEADINGS = (
    "## Big picture",
    "## Stories behind the news",
    "## My view on the trend picks",
    DAY_NOTES_HEADING,
    "## Risks and what I'm watching",
    TICKER_NOTES_HEADING,
)
CURLY_APOSTROPHE = "’"

LOCK_FILE = "research.lock"
STATUS_FILE = "research_status.json"
ANALYSIS_NEXT_FILE = "analysis.next.md"
EVENTS_NEXT_FILE = "events_research.next.toml"
EVENTS_FILE = "events_research.toml"
ORDERS_NEXT_FILE = "orders.next.json"
NEXT_FILES = (ANALYSIS_NEXT_FILE, EVENTS_NEXT_FILE, ORDERS_NEXT_FILE)

# The only files the headless run may write, relative to the home folder it runs in.
WRITABLE_FILES = tuple(f"data/{name}" for name in NEXT_FILES)
# The built-in tools the run gets at all; everything else, MCP servers included, is switched off.
BUILTIN_TOOLS = "WebSearch,WebFetch,Read,Write,Edit"
# Reads stay inside the folder the run starts in, so it cannot open credentials or other projects.
READABLE_FILES = "Read(./**)"
# Loaded with --settings: switches hooks off, so nothing outside this command can approve a tool call.
SETTINGS_FILE = ROOT / "prompts" / "research_settings.json"
# With --restricted the CLI ignores user, project and local settings; this also keeps the user's out by name.
SETTING_SOURCES = "project,local"
DENIED_TOOLS = ("Bash", "PowerShell", "NotebookEdit", "Agent", "Task", "Skill")

CLI_DEFAULT_MODEL = "cli-default"
# A model the CLI rejects fails at once; a failure later than this is something else.
MODEL_REJECTED_WITHIN_SECONDS = 60
# How the CLI words a rejected model (seen on 2.1.257 and 2.1.328), lower case.
MODEL_REJECTION_MARKERS = (
    "does not support this model",
    "unrecognized_model",
    "issue with the selected model",
    "invalid model",
)
HEADLINES_PER_TICKER = 8
MESSAGE_MAX_CHARS = 300
# How long to wait for the CLI to exit once its process tree has been killed, before giving up on it.
KILL_WAIT_SECONDS = 10

ORDERS_NOT_FINISHED = "run did not finish; previous orders kept"
ORDERS_NOT_WRITTEN = "no orders file was written; previous orders kept"
ORDERS_NOT_A_LIST = f"{ORDERS_NEXT_FILE} is not a JSON list; previous orders kept"
ORDERS_ACCOUNT_UNREADABLE = "the Claude account could not be read; previous orders kept"
ACCOUNT_UNAVAILABLE = (
    "The Claude account could not be read for this run, so its cash, positions and live orders are unknown. "
    "Any orders file you write will be ignored and the previous orders kept."
)
BAD_HANDOVER_NOTE = f"; an earlier hand-over could not be read and was set aside as data/{BAD_FILE}"
STALE_PLAN_NOTE = " (stale: from an earlier session)"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)

Runner = Callable[[list[str], str, Path, float], tuple[int, str, str]]


# --- Checking what the run wrote ---------------------------------------------


def _straight_apostrophes(text: str) -> str:
    return text.replace(CURLY_APOSTROPHE, "'")


def validate_analysis(text: str) -> list[str]:
    """What is wrong with an analysis: each required heading must be a line of its own (’ counts as ')."""
    lines = {_straight_apostrophes(line.strip()) for line in text.splitlines()}
    problems = [f"missing heading: {h}" for h in REQUIRED_HEADINGS if _straight_apostrophes(h) not in lines]
    if len(text) < MIN_ANALYSIS_CHARS:
        problems.append("too short")
    return problems


def validate_events_text(text: str) -> list[str]:
    """What is wrong with a research events file: bad TOML, or any entry the app would skip."""
    return parse_events_toml(text, EVENTS_NEXT_FILE)[1]


# --- One run at a time -------------------------------------------------------


def stale_lock_minutes(settings: Settings | None = None) -> int:
    """How old a lock gets before it counts as left behind by a run that died: the run's timeout plus
    RESEARCH_LOCK_STALE_EXTRA_MINUTES. Without settings it reads them, falling back to the default timeout when
    the watchlist can't be read."""
    if settings is None:
        try:
            settings = load_settings()
        except Exception:  # any unreadable watchlist; the page asks this on every poll, so it must not raise
            return RESEARCH_DEFAULT_TIMEOUT_MINUTES + RESEARCH_LOCK_STALE_EXTRA_MINUTES
    return settings.research_timeout_minutes + RESEARCH_LOCK_STALE_EXTRA_MINUTES


def _lock_is_fresh(lock: Path, now: datetime, stale_minutes: float | None) -> bool:
    try:
        held_since = lock.stat().st_mtime
    except FileNotFoundError:
        return False
    if stale_minutes is None:
        stale_minutes = stale_lock_minutes()
    return now.timestamp() - held_since <= stale_minutes * 60


def acquire_lock(lock: Path, now: datetime, stale_minutes: float | None = None) -> bool:
    """Take the lock as of `now`; False if another run holds it. A lock older than `stale_minutes` (by default
    `stale_lock_minutes()`) is reclaimed."""
    if _lock_is_fresh(lock, now, stale_minutes):
        return False
    lock.unlink(missing_ok=True)
    try:
        handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(handle, "w", encoding="utf-8") as f:
        f.write(now.isoformat())
    os.utime(lock, (now.timestamp(), now.timestamp()))
    return True


def release_lock(lock: Path) -> None:
    lock.unlink(missing_ok=True)


def is_running(data_dir: Path, now: datetime, stale_minutes: int | None = None) -> bool:
    """Whether a research run holds the lock and the lock isn't stale (by default, `stale_lock_minutes()`)."""
    return _lock_is_fresh(Path(data_dir) / LOCK_FILE, now, stale_minutes)


# --- Status ------------------------------------------------------------------


def _orders_status(state: str | None, message: str, accepted: int = 0, dropped: list | None = None) -> dict:
    """What became of a run's orders file: "applied" (handed to the loop), "kept" (the previous orders stay), or
    None before the first run."""
    return {"state": state, "message": message, "accepted": accepted, "dropped": dropped or []}


def _blank_status() -> dict:
    return {
        "state": None,
        "started_at": None,
        "finished_at": None,
        "duration_seconds": None,
        "provider": None,
        "model": None,
        "cost_usd": None,
        "usage": None,
        "message": None,
        "log": None,
        "orders": _orders_status(None, ""),
    }


def read_status(data_dir: Path) -> dict:
    """The latest run's status; every value is None before the first run."""
    status = _blank_status()
    path = Path(data_dir) / STATUS_FILE
    if path.exists():
        status |= json.loads(path.read_text(encoding="utf-8"))
    return status


def _write_status(data_dir: Path, status: dict) -> None:
    atomic_write_text(data_dir / STATUS_FILE, json.dumps(status, indent=1))


# --- Prompt ------------------------------------------------------------------


def _score_line(result: dict, score_field: str) -> str:
    """One score with its status, setup (ranked trend rows only), reason and flags."""
    score = result.get(score_field)
    scored = f"{score:.0f}" if score is not None else "not scored"
    label = ", ".join(str(part) for part in (result.get("status"), result.get("setup")) if part)
    line = f"- {result['symbol']}: {scored} ({label}) - {result.get('reason', '')}"
    flags = result.get("flags")
    return f"{line} | flags: {', '.join(flags)}" if flags else line


BEST_HEADER = (
    "Best buys scores (0-100, the combined ranking: trend 25%, value 25%, quality 15%, analysts 15%, "
    "resilience vs the Nasdaq 10%, news 10%; reweighted over the parts with data), with each stock's fundamentals:"
)


def _fundamental_parts(f: dict) -> list[str]:
    """A stock's fundamentals as short data phrases; missing ones are left out."""
    shown = [
        ("forward_pe", lambda v: f"fwd P/E {v:.1f}"),
        ("trailing_pe", lambda v: f"trailing P/E {v:.1f}"),
        ("peg", lambda v: f"PEG {v:.2f}"),
        ("profit_margin", lambda v: f"margin {v * 100:.1f}%"),
        ("free_cashflow", lambda v: f"FCF {big_dollars(v)}"),
        ("debt_to_equity", lambda v: f"debt/equity {v:.0f}%"),
        ("revenue_growth", lambda v: f"revenue growth {signed_pct(v)}"),
        ("earnings_growth", lambda v: f"earnings growth {signed_pct(v)}"),
        ("rec_mean", lambda v: f"analyst rating {v:.2f} (1 strong buy to 5 sell)"),
        ("analyst_count", lambda v: f"{v:.0f} analysts"),
        ("target_mean", lambda v: f"mean target {dollars(v)}"),
    ]
    return [show(f[key]) for key, show in shown if f.get(key) is not None]


def _best_line(row: dict, fundamentals: dict) -> str:
    """One ranked row's Best buys total, its components (n/a with why) and the stock's fundamentals."""
    best = row["best"]
    total = "n/a" if best.get("total") is None else f"{best['total']:.0f}"
    parts = ", ".join(
        f"{c['key']} {c['score']:.0f}" if c.get("score") is not None else f"{c['key']} n/a ({c.get('na')})"
        for c in best.get("components", [])
    )
    line = f"- {row['symbol']}: best {total} | {parts}"
    data = _fundamental_parts(fundamentals.get(row["symbol"]) or {})
    return f"{line} | {', '.join(data)}" if data else line


def _symbols(symbols: list[str] | None) -> str:
    return ", ".join(symbols or []) or "none"


def _headline_lines(headlines: dict) -> list[str]:
    lines = []
    for symbol, items in headlines.items():
        newest = sorted(items, key=lambda h: h.get("published") or "", reverse=True)[:HEADLINES_PER_TICKER]
        lines.append(f"{symbol} ({len(items)} headlines, newest {len(newest)} shown):")
        lines += [
            f"- {h.get('published')} | {h.get('title')} | {h.get('source')} | "
            f"sentiment {h.get('compound', 0):+.2f} | {h.get('url')}"
            for h in newest
        ]
    return lines


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:+.1f}%"


def breadth_lines(mood: dict | None) -> list[str]:
    """The breadth summary as data lines: the label line, the base mood if breadth adjusted it, each signal with
    its points, and the sector leaders and laggards today and over 20 sessions."""
    breadth = (mood or {}).get("breadth")
    if not breadth:
        return []
    lines = [f"Market breadth (data): {breadth.get('line')}"]
    if mood.get("adjusted_by"):
        lines.append(
            f"Mood adjusted by breadth: {mood.get('base_mood')} -> {mood.get('mood')} ({mood['adjusted_by']})"
        )
    lines += [f"- {reason}" for reason in breadth.get("reasons") or []]
    sectors = breadth.get("sectors") or {}
    rows = {r.get("symbol"): r for r in sectors.get("rows") or []}

    def named(symbols: list[str] | None, key: str) -> str:
        found = [f"{s} {rows.get(s, {}).get('name', '')} {_pct(rows.get(s, {}).get(key))}" for s in symbols or []]
        return ", ".join(found) or "n/a"

    lines += [
        f"- Sectors today: leaders {named(sectors.get('leaders_today'), 'change')}; "
        f"laggards {named(sectors.get('laggards_today'), 'change')}",
        f"- Sectors over 20 sessions vs S&P: leaders {named(sectors.get('leaders_20d'), 'rel_20d')}; "
        f"laggards {named(sectors.get('laggards_20d'), 'rel_20d')}",
    ]
    return lines


def summarize_snapshot(meta: dict | None) -> str:
    """The snapshot as text for the prompt: the market mood and breadth, picks, every score with its reason, flags and setup,
    and the top headlines."""
    if not meta:
        return "No price snapshot is available yet, so there are no scores or picks to react to."
    lines = [
        (meta.get("mood") or {}).get("line") or NO_DATA_LINE,
        *breadth_lines(meta.get("mood")),
        f"Market session: {meta.get('session')} (session date {meta.get('session_date')}); "
        f"prices fetched {meta.get('fetched_at')} UTC.",
        f"Best buys (top by the combined score): {_symbols(meta.get('best_picks'))}",
        f"Trend picks: {_symbols(meta.get('trend_picks'))}",
        f"On deck (close to a trend buy): {_symbols(meta.get('on_deck'))}",
        f"In play today: {_symbols(meta.get('most_in_play'))}",
        f"Day-trade picks (in play, with a plan to act on): {_symbols(meta.get('day_picks'))}",
        f"Dip buys (oversold, with a first bounce; against the trend): {_symbols(meta.get('dip_picks'))}",
        "",
        "Trend scores (0-100, for holding weeks to months), with each ranked ticker's setup:",
        *(_score_line(r, "total") for r in meta.get("trend", [])),
        "",
        BEST_HEADER,
        *(_best_line(r, meta.get("fundamentals") or {}) for r in meta.get("trend", []) if r.get("best")),
        "",
        "Day-trade scores (0-100, today only):",
        *(_score_line(r, "score") for r in meta.get("day", [])),
        "",
        "Headlines (time in UTC | title | source | automatic sentiment from -1 to +1 | link):",
        *_headline_lines(meta.get("headlines", {})),
    ]
    if meta.get("errors"):
        lines += ["", "Data problems in this snapshot:", *(f"- {e}" for e in meta["errors"])]
    return "\n".join(lines)


def _plan_lines(plans: dict | None) -> list[str]:
    if not plans:
        return ["- none"]
    return [
        f"- {symbol}: {plan.get('line') or plan.get('headline')}{STALE_PLAN_NOTE if plan.get('stale') else ''}"
        for symbol, plan in plans.items()
    ]


def summarize_plans(meta: dict | None) -> str:
    """The app's rule-based trade plans as text for the prompt: every trend, day and dip plan line, by symbol."""
    if not meta:
        return "No trade plans: there is no price snapshot yet."
    return "\n".join([
        "Trend plans (from daily prices, for holding weeks to months):",
        *_plan_lines(meta.get("trend_plans")),
        "",
        "Day-trade plans (from 5-minute bars, for one session):",
        *_plan_lines(meta.get("day_plans")),
        "",
        f"Dip-buy plans (a buy trigger above today's high; sold at the close after {DIP_TIME_STOP_DAYS} trading days "
        "if neither the stop nor the target hits):",
        *_plan_lines(meta.get("dip_plans")),
        "",
        "Discount ladders (quality names 20%+ under their 52-week high, bought in three tranches with one stop; the "
        "Rules account trades these, your orders can't add tranches):",
        *_plan_lines({s: p for s, p in (meta.get("discount_plans") or {}).items() if p.get("status") == "ok"}),
        "",
        "Trend shorts (Downtrend and Breaking-down names: sell short with the stop above, cover at the target "
        "below; only the valid ones):",
        *_plan_lines({s: p for s, p in (meta.get("short_plans") or {}).items() if p.get("status") in ("ok", "wait")}),
        f"Short picks (the Rules account's): {', '.join(meta.get('short_picks') or []) or 'none'}",
        "",
        "Day shorts (from 5-minute bars, for one session; only the valid ones):",
        *_plan_lines({s: p for s, p in (meta.get("day_short_plans") or {}).items() if p.get("status") == "ok"}),
        f"Day short picks: {', '.join(meta.get('day_short_picks') or []) or 'none'}",
    ])


def _signed_money(value: float) -> str:
    return f"{'-' if round(value, 2) < 0 else '+'}{money(abs(value))}"


def _shares(count: int) -> str:
    return f"{count:,} share" if count == 1 else f"{count:,} shares"


def _pt_day(stored: str) -> str:
    """A time as the accounts store it (ISO 8601), as its PT date."""
    return datetime.fromisoformat(stored).astimezone(PT).date().isoformat()


def _style(row: dict) -> str:
    return f" ({row['style']})" if row.get("style") else ""


def _position_line(position: dict) -> str:
    target = f", target {money(position['target'])}" if position.get("target") is not None else ""
    if position.get("priced", True):
        now = f"now {money(position['price'])}, P&L {_signed_money(position['pnl'])} ({position['pnl_pct']:+.1%})"
    else:
        now = "now unknown (no current price)"
    return (
        f"- {position['symbol']}{_style(position)}{_short(position)}: {_shares(position['shares'])}, "
        f"entry {money(position['entry'])}, "
        f"stop {money(position['stop'])}{target}, {now}, opened {_pt_day(position['entry_at'])}"
    )


def _short(row: dict) -> str:
    """ ", SHORT (cash reserve $X)" for a short position or trade; "" for a long."""
    if row.get("side") != "short":
        return ""
    reserve = f" (cash reserve {money(row['reserve'])})" if row.get("reserve") is not None else ""
    return f", SHORT{reserve}"


def _order_line(order: dict) -> str:
    levels = [order["type"] if order.get("price") is None else f"{order['type']} {money(order['price'])}"]
    levels += [f"{name} {money(order[name])}" for name in ("stop", "target") if order.get(name) is not None]
    status = "" if order["status"] == "open" else f", {order['status']}"
    reason = f"; reason: {order['reason']}" if order.get("reason") else ""
    return (
        f"- {order['side']} {order['symbol']}{_style(order)}: {', '.join(levels)}, expires {order['expires']}"
        f"{status}{reason}"
    )


def _trade_line(trade: dict) -> str:
    change = f" ({trade['pnl_pct']:+.1%})" if trade.get("pnl_pct") is not None else ""
    return (
        f"- {trade['symbol']}{_style(trade)}{_short(trade)}: {_shares(trade['shares'])}, "
        f"entry {money(trade['entry_price'])}, "
        f"exit {money(trade['exit_price'])} on {_pt_day(trade['exit_at'])} ({trade['exit_reason']}), "
        f"P&L {_signed_money(trade['pnl'])}{change}"
    )


def summarize_account(view: dict | None) -> str:
    """The Claude account as text for the prompt: cash, equity, open positions, live orders and the last
    CLAUDE_TRADES_IN_PROMPT closed trades. `view` is `accounts.account_view`; None before the database exists."""
    if not view or view.get("started_on") is None:
        return f"The Claude account has not started yet: {money(ACCOUNT_START_CASH)} cash, no positions."
    trades = view["trades"][:CLAUDE_TRADES_IN_PROMPT]
    return "\n".join([
        f"Cash {money(view['cash'])}; equity {money(view['equity'])} "
        f"({view['total_return']:+.1%} since it started on {view['started_on'].isoformat()}).",
        "",
        "Open positions (prices as of the snapshot):",
        *([_position_line(p) for p in view["positions"]] or ["- none"]),
        "",
        "Live orders (your orders file replaces all of them):",
        *([_order_line(o) for o in view["orders"]] or ["- none"]),
        "",
        f"Closed trades, newest first (at most {CLAUDE_TRADES_IN_PROMPT}):",
        *([_trade_line(t) for t in trades] or ["- none yet"]),
    ])


def _event_line(event: Event) -> str:
    when = f"{event.day:%a %Y-%m-%d}" + (f" {event.time_label}" if event.time_label else "")
    certainty = "estimated date" if event.estimated else "confirmed" if event.confirmed else "not confirmed"
    parts = [f"- {when}: {event.title}", f"{event.kind}, {event.impact} impact", certainty]
    if event.tickers:
        parts.append(", ".join(event.tickers))
    if event.source:
        parts.append(event.source)
    return " | ".join(parts)


def build_prompt(
    template: str,
    meta: dict | None,
    events: list[Event],
    analysis_text: str,
    research_events_text: str,
    now: datetime,
    account_text: str,
    plans_text: str,
    access: str = provider_output.CLI_ACCESS,
    files: str = provider_output.CLI_FILES,
) -> str:
    """The research prompt: the template with the time, snapshot, events, previous outputs, the Claude account
    and the trade plans filled in, plus what the run can do (`access`) and where the watchlist is (`files`): by
    default the CLI's own words."""
    moment = now.astimezone(PT)
    clock = moment.strftime("%I:%M %p").lstrip("0")
    values = {
        "NOW": f"{moment:%A, %B} {moment.day}, {moment.year}, {clock}",
        "SNAPSHOT": summarize_snapshot(meta),
        "EVENTS": "\n".join(_event_line(e) for e in events) or "(no events in the window)",
        "ANALYSIS": analysis_text.strip() or "(none yet: this is the first analysis)",
        "RESEARCH_EVENTS": research_events_text.strip() or "(none yet)",
        "ACCOUNT": account_text.strip(),
        "PLANS": plans_text.strip(),
        "ACCESS": access,
        "FILES": files,
    }
    # One pass, so a placeholder that appears inside an input is left as it is.
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values.get(m.group(1), m.group(0)), template)


def _read_text_or_empty(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _upcoming_events(p: Paths, settings: Settings, meta: dict | None, today: date) -> list[Event]:
    """The app's "Coming up" list: hand-kept, research and Yahoo earnings dates for the window."""
    manual, _ = load_events(p.events, "events.toml")
    research, _ = load_events(p.data / EVENTS_FILE, EVENTS_FILE)
    earnings_dates = {
        symbol: [date.fromisoformat(day) for day in days] for symbol, days in (meta or {}).get("earnings", {}).items()
    }
    names = {t.symbol: t.name for t in settings.tickers}
    return upcoming(merge_events(manual, research, earnings_events(earnings_dates, names)), today)


def _is_old(meta: dict, started: datetime) -> bool:
    """Whether a snapshot was fetched more than RESEARCH_REFRESH_IF_OLDER_MINUTES before the run started."""
    try:
        age = started - datetime.fromisoformat(meta["fetched_at"])
    except (KeyError, TypeError, ValueError):
        return True
    return age > timedelta(minutes=RESEARCH_REFRESH_IF_OLDER_MINUTES)


def _fresh_snapshot(p: Paths, started: datetime, refresh: Callable[..., bool], log: Path) -> Loaded | None:
    """The snapshot, refreshed first when there is none or it is old, so a run before the server is up still has
    today's numbers. A failed refresh leaves the run with what there was."""
    snapshot = load_snapshot(p.data)
    if snapshot is not None and not _is_old(snapshot.meta, started):
        return snapshot
    try:
        saved = refresh(now=started)
    except Exception:  # the refresh is a courtesy: never let it stop the research
        _append_log(log, "refresh error", traceback.format_exc())
        saved = False
    _append_log(log, "refresh", "fresh snapshot saved" if saved else f"refresh failed; see logs/{fetch.LOG_FILE}")
    return load_snapshot(p.data) if saved else snapshot


def _claude_account(p: Paths, prices: dict[str, float], log: Path) -> tuple[dict | None, bool]:
    """The Claude account as the Accounts tab shows it, read-only, and whether it could be read. The view is None
    before the database exists (readable: not started) and when it can't be read (logged; the run goes on without
    it, but its orders are not handed over, since "no positions" would drop sells and cancel live orders)."""
    try:
        conn = connect_readonly(p.data / DB_FILE)
        if conn is None:
            return None, True
        try:
            return account_view(conn, ACCOUNT, prices), True
        finally:
            conn.close()
    except Exception:
        _append_log(log, "error", f"the Claude account could not be read; the run goes on without it\n"
                    f"{traceback.format_exc()}")
        return None, False


# --- Running Claude ----------------------------------------------------------


def claude_command(model: str | None, claude_path: str) -> list[str]:
    """The headless command: web search and fetch, reads inside the run's folder, writes to the three next files.

    The user's own Claude Code settings, hooks, plugins and MCP servers are all kept out of the run.
    """
    write_rules = [f"{tool}({path})" for path in WRITABLE_FILES for tool in ("Write", "Edit")]
    return [
        claude_path,
        "-p",
        *(["--model", model] if model else []),
        "--output-format",
        "json",
        "--restricted",
        "--setting-sources",
        SETTING_SOURCES,
        "--settings",
        str(SETTINGS_FILE),
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--tools",
        BUILTIN_TOOLS,
        "--allowedTools",
        "WebSearch",
        "WebFetch",
        READABLE_FILES,
        *write_rules,
        "--disallowedTools",
        *DENIED_TOOLS,
    ]


def _kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW, check=False
    )


def run_claude(cmd: list[str], prompt: str, cwd: Path, timeout_s: float) -> tuple[int, str, str]:
    """Run the CLI with the prompt on stdin; returns (exit code, stdout, stderr). Raises TimeoutError."""
    process = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    try:
        stdout, stderr = process.communicate(prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        # claude.cmd starts node underneath; killing only the shell would leave the run going.
        _kill_tree(process.pid)
        try:
            process.communicate(timeout=KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()  # the tree kill didn't take; stop waiting rather than hang the run
        raise TimeoutError(f"claude ran longer than {timeout_s:.0f} s") from None
    return process.returncode, stdout, stderr


def _cli_result(stdout: str) -> dict:
    """The CLI's JSON result object, or {} when stdout isn't one."""
    try:
        parsed = json.loads(stdout)
    except ValueError:
        return {}
    if isinstance(parsed, list):  # with verbose output the CLI prints every message; the result is last
        parsed = next((m for m in reversed(parsed) if isinstance(m, dict) and m.get("type") == "result"), {})
    return parsed if isinstance(parsed, dict) else {}


def _last_line(*texts: str) -> str:
    """The last non-empty line of the first text that has one, kept short enough for the status."""
    for text in texts:
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if lines:
            return lines[-1][:MESSAGE_MAX_CHARS]
    return "no output"


def _append_log(log: Path, title: str, body: str) -> None:
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"===== {title} =====\n{body.rstrip()}\n\n")


def _model_was_rejected(stdout: str, stderr: str) -> bool:
    """Whether the CLI's own error text, not the rest of its JSON, says it refused the model."""
    result = _cli_result(stdout)
    said = str(result.get("result") or "") if result else stdout
    return any(marker in f"{said} {stderr}".lower() for marker in MODEL_REJECTION_MARKERS)


def _events_problems(events_next: Path) -> list[str]:
    """What is wrong with the events file the run wrote; nothing if it wrote none."""
    if not events_next.exists():
        return []
    try:
        text = events_next.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        return [f"{EVENTS_NEXT_FILE}: {err}"]
    return validate_events_text(text)


def _check_and_swap(p: Paths) -> tuple[list[str], list[str]]:
    """Swap in what is sound; returns (analysis problems, events problems).

    A bad analysis changes nothing. A good one goes in first, and stays even when the events file has to be left
    behind, whether it is invalid or can't be swapped in.
    """
    analysis_next = p.data / ANALYSIS_NEXT_FILE
    events_next = p.data / EVENTS_NEXT_FILE
    if not analysis_next.exists():
        return [f"{ANALYSIS_NEXT_FILE} was not written"], []
    problems = validate_analysis(analysis_next.read_text(encoding="utf-8"))
    if problems:
        return problems, []
    events_problems = _events_problems(events_next)
    replace_with_retry(analysis_next, p.analysis)
    if events_next.exists() and not events_problems:
        try:
            replace_with_retry(events_next, p.data / EVENTS_FILE)
        except OSError as err:
            events_problems = [str(err)]
    return [], events_problems


def _status_drops(dropped: list[dict]) -> list[dict]:
    """The dropped entries as the status lists them: those past the entry limit become one summary entry."""
    listed = [drop for drop in dropped if drop["reason"] != TOO_MANY]
    if overflow := len(dropped) - len(listed):
        listed.append({"entry": None, "reason": f"{overflow:,} more entries dropped: {TOO_MANY}"})
    return listed


def _hand_over_orders(
    p: Paths, settings: Settings, meta: dict | None, account: dict | None, prices: dict[str, float],
    started: datetime, model: str, handed: list[dict] | None = None,
) -> dict:
    """Judge the orders file of a run that finished, on its own (A11): a JSON list is validated against the
    watchlist, the Claude account's positions and the latest prices, and handed to the loop; anything else keeps
    the previous orders. Returns the status's "orders"."""
    orders_next = p.data / ORDERS_NEXT_FILE
    if not orders_next.exists():
        return _orders_status("kept", ORDERS_NOT_WRITTEN)
    # Bytes that aren't UTF-8 can't be JSON outside a string, and inside one they are only text.
    raw = parse_orders_text(orders_next.read_bytes().decode("utf-8", errors="replace"))
    if raw is None:
        return _orders_status("kept", ORDERS_NOT_A_LIST)
    positions = (account or {}).get("positions", [])
    held = {position["symbol"]: position["stop"] for position in positions}
    shorts = {position["symbol"] for position in positions if position.get("side") == "short"}
    tickers = {ticker.symbol: ticker for ticker in settings.tickers}
    valid, dropped = validate_orders(raw, tickers=tickers, held=held, prices=prices, shorts=shorts)
    if handed is not None:
        handed.extend(valid)
    plans = {style: (meta or {}).get(f"{style}_plans") or {} for style in (*STYLES, "short", "day_short")}
    write_pending(
        p.data, valid=valid, dropped=dropped, started_at=started, model=model,
        session_date=orders_session_date(started), plans=plans,
    )
    with contextlib.suppress(OSError):  # handed over already; the next run deletes it before it starts anyway
        orders_next.unlink()
    accepted = f"{len(valid):,} order{'' if len(valid) == 1 else 's'} accepted"
    return _orders_status("applied", f"{accepted}, {len(dropped):,} dropped", len(valid), _status_drops(dropped))


def _blocked_note(result: dict) -> str:
    """How many tool calls the CLI's permissions refused during the run, for the status message."""
    denials = result.get("permission_denials")
    count = len(denials) if isinstance(denials, list) else 0
    if not count:
        return ""
    return f"; {count} tool call{' was' if count == 1 else 's were'} blocked (see the log)"


def _research(
    p: Paths, settings: Settings, status: dict, started: datetime, now, runner: Runner, claude_path,
    refresh: Callable[..., bool], log: Path, extra: dict | None = None, post: Post = http_post,
    keys: dict | None = None,
) -> dict:
    """Steps 3 to 9 of a run; returns its state and message. `extra` collects what the journal keeps beyond the
    status: the market mood and the orders handed over.

    The model, cost and orders go into `status` as soon as each is known, so they stand even if a later step
    raises (say, orders handed over before the analysis swap failed).
    """
    snapshot = _fresh_snapshot(p, started, refresh, log)
    meta = snapshot.meta if snapshot else None
    extra = {} if extra is None else extra
    extra["mood"] = journal.mood_of(meta)
    prices = market_view(snapshot, started).prices if snapshot else {}
    account, account_readable = _claude_account(p, prices, log)
    provider_id = status.get("provider") or providers.CLI
    api = provider_id != providers.CLI
    access = {}
    if api:
        access = {
            "access": provider_output.api_access(providers.PROVIDERS[provider_id].web_search),
            "files": provider_output.api_files(_read_text_or_empty(p.watchlist), _read_text_or_empty(p.events)),
        }
    prompt = build_prompt(
        p.prompt.read_text(encoding="utf-8"),
        meta,
        _upcoming_events(p, settings, meta, started.astimezone(PT).date()),
        _read_text_or_empty(p.analysis),
        _read_text_or_empty(p.data / EVENTS_FILE),
        started,
        summarize_account(account) if account_readable else ACCOUNT_UNAVAILABLE,
        summarize_plans(meta),
        **access,
    ) + (provider_output.REPLY_FORMAT if api else "")
    _append_log(log, "prompt", prompt)

    if api:
        failed, note = _run_api(p, settings, status, provider_id, prompt, log, post, keys)
        if failed is not None:
            return failed
        return _finish(p, settings, meta, account, account_readable, prices, started, status, extra, log, note, "")

    claude_path = claude_path or shutil.which("claude")
    if not claude_path:
        return {"state": "failed", "message": "the claude command was not found on PATH"}
    if not SETTINGS_FILE.exists():
        return {"state": "failed", "message": f"{SETTINGS_FILE} is missing, so the run would not be isolated"}
    for name in NEXT_FILES:
        (p.data / name).unlink(missing_ok=True)

    model = status["model"]
    timeout_s = settings.research_timeout_minutes * 60
    fallback_note = ""
    try:
        attempt_started = now()
        code, stdout, stderr = runner(claude_command(model, claude_path), prompt, p.home, timeout_s)
        _append_log(log, f"claude --model {model}: exit code {code}", f"stdout:\n{stdout}\n\nstderr:\n{stderr}")
        rejected_fast = now() - attempt_started <= timedelta(seconds=MODEL_REJECTED_WITHIN_SECONDS)
        if code != 0 and rejected_fast and _model_was_rejected(stdout, stderr):
            fallback_note = f"; {model} was rejected, so the CLI's default model was used"
            status["model"] = CLI_DEFAULT_MODEL
            _append_log(log, "fallback", f"{model} was rejected; running again on the CLI's default model")
            code, stdout, stderr = runner(claude_command(None, claude_path), prompt, p.home, timeout_s)
            _append_log(log, f"claude (default model): exit code {code}", f"stdout:\n{stdout}\n\nstderr:\n{stderr}")
    except TimeoutError:
        return {"state": "failed", "message": f"timed out after {settings.research_timeout_minutes} min"}

    result = _cli_result(stdout)
    if isinstance(result.get("total_cost_usd"), (int, float)):
        status["cost_usd"] = result["total_cost_usd"]
    blocked_note = _blocked_note(result)
    if code != 0 or result.get("is_error"):
        detail = _last_line(str(result.get("result") or ""), stderr, stdout)
        return {"state": "failed", "message": f"claude failed (exit code {code}): {detail}{blocked_note}"}
    return _finish(
        p, settings, meta, account, account_readable, prices, started, status, extra, log, fallback_note, blocked_note,
    )


def _run_api(
    p: Paths, settings: Settings, status: dict, provider_id: str, prompt: str, log: Path, post: Post,
    keys: dict | None,
) -> tuple[dict | None, str]:
    """Ask an API provider and write the .next files from its reply. Returns (a failed state, or None when the run
    finished; the notes for the message). The reply is untrusted text: it is only cut into sections and written to
    the three fixed file names, which the shared checks then judge."""
    label = providers.provider_label(provider_id)
    keys = providers.load_keys() if keys is None else keys
    ok, why = providers.usable(provider_id, keys)
    if not ok:
        return {"state": "failed", "message": f"{label}: {why}"}, ""
    for name in NEXT_FILES:
        (p.data / name).unlink(missing_ok=True)
    timeout_s = settings.research_timeout_minutes * 60
    try:
        result = providers.run_api(provider_id, prompt, status["model"], keys, timeout_s, post=post)
    except TimeoutError:
        return {"state": "failed", "message": f"timed out after {settings.research_timeout_minutes} min"}, ""
    except ProviderError as exc:
        _append_log(log, f"{provider_id} error", str(exc))
        return {"state": "failed", "message": f"{label} failed: {exc}"[:MESSAGE_MAX_CHARS]}, ""
    reply = result.reply
    status["cost_usd"] = result.cost_usd
    status["usage"] = {
        "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens,
        "cached_input_tokens": reply.cached_input_tokens, "web_searches": reply.web_searches,
    }
    _append_log(
        log, f"{provider_id} --model {status['model']}", f"usage: {json.dumps(status['usage'])}\n\nreply:\n{result.raw_text}",
    )
    for name, text in (
        (ANALYSIS_NEXT_FILE, result.analysis), (EVENTS_NEXT_FILE, result.events), (ORDERS_NEXT_FILE, result.orders),
    ):
        if text is not None:
            atomic_write_text(p.data / name, text)
    if result.analysis is None:
        why = reply.note or "the reply had no analysis section"
        return {"state": "failed", "message": f"{label}: {why}; previous analysis kept"[:MESSAGE_MAX_CHARS]}, ""
    return None, "".join(f"; {note}" for note in result.notes)


def _finish(
    p: Paths, settings: Settings, meta: dict | None, account: dict | None, account_readable: bool,
    prices: dict[str, float], started: datetime, status: dict, extra: dict, log: Path, fallback_note: str,
    blocked_note: str,
) -> dict:
    """The rest of a run that finished, whoever wrote its files: hand over the orders, then check and swap the
    analysis and events."""
    # The run finished, so its orders count whatever the analysis checks say.
    try:
        if account_readable:
            status["orders"] = _hand_over_orders(
                p, settings, meta, account, prices, started, status["model"], handed=extra.setdefault("handed", []),
            )
        else:
            status["orders"] = _orders_status("kept", ORDERS_ACCOUNT_UNREADABLE)
    except Exception as exc:
        _append_log(log, "error", traceback.format_exc())
        status["orders"] = _orders_status("kept", f"orders could not be handed over: {exc}; previous orders kept")
    problems, events_problems = _check_and_swap(p)
    if problems:
        return {"state": "failed", "message": "; ".join(problems) + blocked_note}
    events_note = f"; events file kept: {'; '.join(events_problems)}"[:MESSAGE_MAX_CHARS] if events_problems else ""
    return {"state": "done", "message": f"analysis updated{fallback_note}{events_note}{blocked_note}"}


def run_research(
    settings: Settings | None = None,
    *,
    model: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(PT),
    runner: Runner = run_claude,
    claude_path: str | None = None,
    refresh: Callable[..., bool] = fetch.refresh,
    session: str | None = None,
    provider: str | None = None,
    post: Post = http_post,
    keys: dict | None = None,
) -> dict:
    """Run one research pass and return its status. Never raises; a failed run leaves the old files alone, and
    the Claude account's previous orders too. Every finished or failed run is kept in the journal (tracker.journal)
    under `session` (morning, catch-up or manual)."""
    p = paths()
    lock = p.data / LOCK_FILE
    started = now()
    try:
        settings = settings or load_settings()
        unreadable = None
    except Exception as exc:  # recorded as the run's failure once the lock is held
        settings, unreadable = None, exc
    if not acquire_lock(lock, started, stale_lock_minutes(settings)):
        return read_status(p.data) | {"state": "running", "message": "already running"}

    log = p.logs / f"research-{started.astimezone(PT):%Y%m%d-%H%M}.log"
    status = _blank_status() | {"state": "running", "started_at": started.isoformat(), "log": str(log)}
    extra: dict = {}
    try:
        try:
            if unreadable is not None:
                raise unreadable
            status["provider"] = provider or user_settings.research_provider()
            status["model"] = model or user_settings.research_model(settings.research_model)
            _write_status(p.data, status)
            status |= _research(
                p, settings, status, started, now, runner, claude_path, refresh, log, extra, post=post, keys=keys,
            )
        except Exception as exc:
            _append_log(log, "error", traceback.format_exc())
            status |= {"state": "failed", "message": f"{type(exc).__name__}: {exc}"[:MESSAGE_MAX_CHARS]}
        if status["orders"]["state"] is None:
            status["orders"] = _orders_status("kept", ORDERS_NOT_FINISHED)
        if (p.data / BAD_FILE).exists():
            status["orders"]["message"] += BAD_HANDOVER_NOTE
        finished = now()
        status |= {
            "finished_at": finished.isoformat(),
            "duration_seconds": round((finished - started).total_seconds()),
        }
        _append_log(log, "result", json.dumps(status, indent=1))
        try:
            _write_status(p.data, status)
        except Exception:
            with contextlib.suppress(OSError):
                _append_log(log, "error", f"the status file could not be written\n{traceback.format_exc()}")
        _keep_in_journal(p, status, extra, session, log)
    finally:
        release_lock(lock)
    return status


def _keep_in_journal(p: Paths, status: dict, extra: dict, session: str | None, log: Path) -> None:
    """Add the run to the journal: the analysis it promoted, or a short failed entry. A journal that can't be
    written is logged and the run goes on."""
    if status["state"] not in journal.STATES:
        return
    try:
        analysis = p.analysis.read_text(encoding="utf-8") if status["state"] == "done" else None
        entry = journal.build_entry(
            status, analysis=analysis, handed=extra.get("handed"), mood=extra.get("mood"), session=session,
        )
        journal.save_entry(p.data, entry)
    except Exception:
        with contextlib.suppress(OSError):
            _append_log(log, "journal error", f"the run could not be kept in the journal\n{traceback.format_exc()}")


def launch_background(model: str | None = None, session: str | None = None) -> None:
    """Start a research run in its own windowless process and return at once; `session` says what started it
    (catch-up), for the journal."""
    subprocess.Popen(
        [
            sys.executable, "-m", "tracker.research", *(["--model", model] if model else []),
            *(["--session", session] if session else []),
        ],
        cwd=paths().home,
        creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
    )


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Research the news, rewrite analysis.md and hand over the Claude account's orders, with the "
        "provider and model chosen in the page's Auto menu (data/settings.json)."
    )
    parser.add_argument("--model", help="run this once on another model, without changing the saved choice")
    parser.add_argument(
        "--provider", choices=providers.PROVIDER_IDS,
        help="run this once with another provider, without changing the saved choice (give --model too)",
    )
    parser.add_argument("--scheduled", action="store_true", help="the weekday morning task: skip market holidays")
    parser.add_argument(
        "--session", choices=journal.SESSIONS, help="what started the run, for the journal (default: manual)"
    )
    args = parser.parse_args(argv)
    if args.scheduled and not is_trading_day((now or datetime.now(PT)).astimezone(ET).date()):
        print("Not a trading day; skipping.")
        return 0
    if args.scheduled and not user_settings.load()["auto_research"]:
        print("auto research is off; skipping.")
        stamp = (now or datetime.now(PT)).astimezone(PT)
        _append_log(paths().logs / f"research-{stamp:%Y%m%d-%H%M}.log", "skipped", "auto research is off")
        return 0
    session = "morning" if args.scheduled else args.session or "manual"
    status = run_research(
        model=args.model or (providers.default_model(args.provider) if args.provider else None),
        session=session, **({"provider": args.provider} if args.provider else {}),
    )
    print(f"{status['state']}: {status['message']}")
    return 0 if status["state"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
