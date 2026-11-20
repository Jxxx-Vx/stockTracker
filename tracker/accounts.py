"""The simulated accounts (addendum A11): the SQLite store, position sizing, fill rules and decision logs.

The server's market loop is the only writer of data/accounts.db; everything else opens it with
`connect_readonly`. The database runs in WAL mode, so starting over means deleting accounts.db together with
its accounts.db-wal and accounts.db-shm files.

A decision log is a JSON list of {"step", "title", "at", "lines"}, appended when something happens and never
rebuilt. Steps follow A11: 1 why this trade, 2 why this price, 3 why this many shares, 4 stops and targets,
5 why it closed, 6 never filled or rejected.
"""

import json
import math
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import fmean
from typing import Literal

from tracker.config import (
    ACCOUNT_POSITION_CAP,
    ACCOUNT_REJECTED_SHOWN,
    ACCOUNT_RISK_FRACTION,
    ACCOUNT_START_CASH,
    DISCOUNT_PART_SOLD,
    EQUITY_GAP_MINUTES,
    HEAT_CAP,
    HEAT_MIN_FIT,
    MARKET_BENCHMARK,
    MAX_DAY_POSITIONS,
    MAX_OPEN_POSITIONS,
    SLIPPAGE,
    paths,
)
from tracker.market import (
    ET,
    REGULAR_OPEN,
    format_pt_time,
    is_regular_time,
    is_trading_day,
    previous_trading_day,
    regular_close,
    regular_minutes_between,
)
from tracker.plans import money

ACCOUNTS = ("rules", "claude")
PERSONA_PREFIX = "persona:"  # a Traders persona's account: "persona:<id>", beside the two above
DB_FILE = "accounts.db"
LABELS = {"rules": "Rules", "claude": "Claude"}
SIDES = ("buy", "sell")
STYLES = ("day", "trend", "dip", "discount")
ORDER_TYPES = ("market", "limit", "trigger", "close_above")
EXPIRES = ("today", "gtc")
ORDER_STATUSES = ("open", "armed", "filled", "expired", "cancelled", "rejected")
LIVE_STATUSES = ("open", "armed")
NOT_FILLED_STATUSES = ("rejected", "expired", "cancelled")
EXIT_REASONS = (
    "stop", "target", "end of day", "end of day (late)", "trend stop", "sell order", "time stop", "part sale",
)
STEP_TITLES = {
    1: "Why this trade",
    2: "Why this price",
    3: "Why this many shares",
    4: "Stops and targets",
    5: "Why it closed",
    6: "Never filled or rejected",
}
_NOT_FILLED_TITLES = {"rejected": "Rejected", "expired": "Expired", "cancelled": "Cancelled"}
_BINDING_WORDS = {
    "risk": "the risk budget", "position cap": "the position cap", "cash": "available cash",
    "heat cap": "the portfolio heat cap",
}
_MINUS = "−"  # the minus sign shown to the user
_EPS = 1e-9  # float tolerance when a share count divides out exactly

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    name TEXT PRIMARY KEY,
    cash REAL NOT NULL,
    started_at TEXT NOT NULL,
    position_cap REAL,                       -- the most of equity one position may take; NULL: ACCOUNT_POSITION_CAP
    max_positions INTEGER                    -- open positions at most, day ones included; NULL: the shared limits
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    style TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT '',
    price REAL,
    stop REAL,
    target REAL,
    cap REAL,                                -- a buy-now market order's most it pays (the plan's cap)
    expires TEXT NOT NULL DEFAULT '',
    session_date TEXT,
    status TEXT NOT NULL,
    status_reason TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    closed_at TEXT,
    position_id INTEGER,
    where_lines TEXT NOT NULL DEFAULT '[]',  -- where the level came from, written into step 2 at the fill
    log TEXT NOT NULL DEFAULT '[]',
    risk_fraction REAL,                      -- the risk budget it is sized on; NULL: ACCOUNT_RISK_FRACTION
    levels_lines TEXT NOT NULL DEFAULT '[]', -- where the stop and the target came from, written into step 4 at the fill
    in_play TEXT,                            -- a Rules day buy's in-play reason: move, volume, or move and volume
    heat_cap REAL,                           -- the portfolio heat cap its fill is sized under; NULL: none
    position_cap REAL,                       -- the most of equity this buy may take; NULL: the account's cap
    ladder TEXT                              -- a discount tranche's ladder record (JSON); NULL for other buys
);
CREATE INDEX IF NOT EXISTS orders_by_status ON orders (status, account);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    symbol TEXT NOT NULL,
    style TEXT NOT NULL,
    shares INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    entry_at TEXT NOT NULL,
    entry_bar_ts TEXT,
    stop REAL NOT NULL,
    initial_stop REAL NOT NULL,
    target REAL,
    status TEXT NOT NULL,
    exit_price REAL,
    exit_at TEXT,
    exit_reason TEXT,
    pnl REAL,
    entry_reason TEXT NOT NULL DEFAULT '',
    order_id INTEGER,
    log TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS positions_by_status ON positions (status, account);
CREATE TABLE IF NOT EXISTS equity (
    account TEXT NOT NULL,
    ts TEXT NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    qqq REAL
);
CREATE INDEX IF NOT EXISTS equity_by_time ON equity (ts);
CREATE INDEX IF NOT EXISTS equity_by_account ON equity (account, ts);
CREATE INDEX IF NOT EXISTS positions_by_account ON positions (account, status);
CREATE INDEX IF NOT EXISTS orders_by_account ON orders (account, status);
CREATE TABLE IF NOT EXISTS trader_ranks (  -- the Traders leaderboard at each session's close (tracker.traders)
    session TEXT NOT NULL,
    account TEXT NOT NULL,
    rank INTEGER NOT NULL,                   -- 1 = the best return since its start
    total_return REAL NOT NULL,
    PRIMARY KEY (session, account)
);
CREATE TABLE IF NOT EXISTS notes (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Bar:
    ts: datetime
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Sizing:
    shares: int
    binding: Literal["risk", "position cap", "cash", "heat cap"]
    equity: float
    cash: float
    risk_budget: float
    risk_per_share: float
    risk_shares: int
    cap_shares: int
    cash_shares: int
    dollars_at_risk: float
    pct_at_risk: float
    risk_fraction: float = ACCOUNT_RISK_FRACTION
    position_cap: float = ACCOUNT_POSITION_CAP
    heat: dict | None = None  # under a heat cap: {"cap", "used", "room"} in dollars of risk (portfolio_heat)
    heat_shares: int | None = None  # the shares the heat cap's room allows

    @property
    def uncapped_shares(self) -> int:
        """The shares the other three limits allow: what the buy would get without the heat cap."""
        return min(self.risk_shares, self.cap_shares, self.cash_shares)


# --- Small helpers ----------------------------------------------------------------


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _iso(moment: datetime) -> str:
    """An aware time as stored: ISO 8601 in ET, to the second."""
    _require(moment.tzinfo is not None, "times must be timezone-aware")
    return moment.astimezone(ET).isoformat(timespec="seconds")


def _number(value) -> float | None:
    """A finite number above 0 as a float, else None (strings, bools, NaN and negatives are not prices)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _shares(count: int) -> str:
    return f"{count:,} share" if count == 1 else f"{count:,} shares"


def _signed(value: float, text: str) -> str:
    """`text` (already unsigned) with + or the minus sign shown to the user."""
    return f"{_MINUS if value < 0 else '+'}{text}"


def _held(delta: timedelta) -> str:
    minutes = max(int(delta.total_seconds() // 60), 0)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"held {days}d {hours}h"
    return f"held {hours}h {minutes}m" if hours else f"held {minutes}m"


def _bar_line(bar: Bar) -> str:
    return f"bar {format_pt_time(bar.ts)} PT, close {money(bar.close)}"


def _entry(step: int, lines: Iterable[str], now: datetime, title: str | None = None) -> dict:
    """One decision-log step."""
    return {"step": step, "title": title or STEP_TITLES[step], "at": _iso(now), "lines": list(lines)}


def _append(conn: sqlite3.Connection, table: str, row_id: int, entries: list[dict]) -> None:
    """Add steps to the end of a row's decision log."""
    row = conn.execute(f"SELECT log FROM {table} WHERE id = ?", (row_id,)).fetchone()
    if row is None:
        raise KeyError(f"no {table} row {row_id}")
    log = json.loads(row["log"]) + entries
    conn.execute(f"UPDATE {table} SET log = ? WHERE id = ?", (json.dumps(log, ensure_ascii=False), row_id))


def _dict(row: sqlite3.Row) -> dict:
    """A row as a dict, with its JSON columns parsed."""
    out = dict(row)
    for key in ("log", "where_lines"):
        if key in out:
            out[key] = json.loads(out[key])
    return out


# --- Store ------------------------------------------------------------------------


def _db_path(path: Path | None) -> Path:
    return Path(path) if path is not None else paths().data / DB_FILE


# Columns added after the first version: a database from before gains each one, NULL or [] on its existing rows.
_ADDED_COLUMNS = (
    ("orders", "risk_fraction", "REAL"),
    ("orders", "levels_lines", "TEXT NOT NULL DEFAULT '[]'"),
    ("orders", "in_play", "TEXT"),
    ("orders", "heat_cap", "REAL"),
    ("orders", "position_cap", "REAL"),
    ("orders", "ladder", "TEXT"),
    ("accounts", "position_cap", "REAL"),
    ("accounts", "max_positions", "INTEGER"),
)


class BatchingConnection(sqlite3.Connection):
    """The writer's connection. Inside `batch(conn)` the engine's own `with conn:` blocks join the batch's one
    transaction instead of each committing, so many small changes cost one commit."""

    batch_depth = 0

    def __exit__(self, exc_type, exc, tb):
        if self.batch_depth:
            return False  # the batch commits or rolls back
        return super().__exit__(exc_type, exc, tb)


@contextmanager
def batch(conn: sqlite3.Connection) -> Iterator[None]:
    """One transaction for everything the block does: committed at the end, rolled back whole when it raises.

    Nested batches join the outermost. On a connection that isn't a BatchingConnection it is a plain `with conn:`.
    """
    if not isinstance(conn, BatchingConnection):
        with conn:
            yield
        return
    conn.batch_depth += 1
    try:
        yield
    except BaseException:
        conn.batch_depth -= 1
        if not conn.batch_depth:
            conn.rollback()
        raise
    conn.batch_depth -= 1
    if not conn.batch_depth:
        conn.commit()


def connect(path: Path | None = None) -> sqlite3.Connection:
    """The writer's (the loop's) connection: creates the file and tables if needed, in WAL mode; rows are Rows.

    A database from an earlier version gains the columns added since (_ADDED_COLUMNS).
    """
    conn = sqlite3.connect(_db_path(path), factory=BatchingConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        for table, column, definition in _ADDED_COLUMNS:
            columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                with conn:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    except Exception:
        conn.close()
        raise
    return conn


def connect_readonly(path: Path | None = None) -> sqlite3.Connection | None:
    """A read-only connection for everything but the loop; None when the database doesn't exist yet."""
    path = _db_path(path)
    if not path.exists():
        return None
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def is_account(name) -> bool:
    """One of the two accounts, or a persona's ("persona:<id>")."""
    if not isinstance(name, str):
        return False
    return name in ACCOUNTS or (name.startswith(PERSONA_PREFIX) and len(name) > len(PERSONA_PREFIX))


def _scope(account: str | Iterable[str] | None) -> tuple[str, list[str]]:
    """The SQL test and parameters for "these accounts": None is the two accounts (never the personas), a name
    one account, and a list of names those accounts."""
    names = list(ACCOUNTS) if account is None else [account] if isinstance(account, str) else list(account)
    if not names:
        return "0", []
    return f"account IN ({', '.join('?' * len(names))})", names


_IN_ACCOUNTS = f"IN ({', '.join('?' * len(ACCOUNTS))})"


def _account(conn: sqlite3.Connection, account: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM accounts WHERE name = ?", (account,)).fetchone()


def _cash(conn: sqlite3.Connection, account: str) -> float:
    row = _account(conn, account)
    if row is None:
        raise KeyError(f"the {account} account has not started")
    return row["cash"]


def _add_cash(conn: sqlite3.Connection, account: str, amount: float) -> None:
    conn.execute("UPDATE accounts SET cash = ? WHERE name = ?", (round(_cash(conn, account) + amount, 2), account))


def ensure_started(conn: sqlite3.Connection, now: datetime) -> bool:
    """Create both accounts with ACCOUNT_START_CASH on a trading day; True once they exist."""
    count = conn.execute(f"SELECT COUNT(*) FROM accounts WHERE name {_IN_ACCOUNTS}", ACCOUNTS).fetchone()[0]
    if count >= len(ACCOUNTS):
        return True
    if not is_trading_day(now.astimezone(ET).date()):
        return False
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO accounts (name, cash, started_at) VALUES (?, ?, ?)",
            [(name, ACCOUNT_START_CASH, _iso(now)) for name in ACCOUNTS],
        )
    return True


def start_at_close(conn: sqlite3.Connection, day: date, qqq_close: float) -> datetime:
    """Start both accounts with ACCOUNT_START_CASH at `day`'s regular close, with an opening equity point there
    whose QQQ price, `qqq_close`, is the benchmark's baseline. Returns the start time.

    Raises ValueError, and changes nothing, when `day` isn't a trading day, the close isn't a price or the
    accounts have already started.
    """
    _require(is_trading_day(day), f"{day} is not a trading day")
    qqq = _number(qqq_close)
    _require(qqq is not None, "QQQ's close must be a price")
    started = conn.execute(f"SELECT COUNT(*) FROM accounts WHERE name {_IN_ACCOUNTS}", ACCOUNTS).fetchone()[0]
    _require(started == 0, "the accounts have already started")
    at = datetime.combine(day, regular_close(day), tzinfo=ET)
    with conn:
        conn.executemany(
            "INSERT INTO accounts (name, cash, started_at) VALUES (?, ?, ?)",
            [(name, ACCOUNT_START_CASH, _iso(at)) for name in ACCOUNTS],
        )
        conn.executemany(
            "INSERT INTO equity (account, ts, equity, cash, qqq) VALUES (?, ?, ?, ?, ?)",
            [(name, _iso(at), ACCOUNT_START_CASH, ACCOUNT_START_CASH, qqq) for name in ACCOUNTS],
        )
    return at


def started_on(conn: sqlite3.Connection) -> date | None:
    """The ET date the accounts started, or None before they exist."""
    value = conn.execute(f"SELECT MIN(started_at) FROM accounts WHERE name {_IN_ACCOUNTS}", ACCOUNTS).fetchone()[0]
    return None if value is None else datetime.fromisoformat(value).astimezone(ET).date()


def start_account(
    conn: sqlite3.Connection, account: str, now: datetime, qqq: float | None, *, position_cap: float, max_positions: int
) -> bool:
    """Start a persona's account with ACCOUNT_START_CASH at `now`, with an opening equity point beside QQQ's price
    (its benchmark baseline), or bring an existing one's limits up to date. True when it was started now."""
    _require(account.startswith(PERSONA_PREFIX) and is_account(account), f"not a persona account {account!r}")
    _require(_number(position_cap) is not None and position_cap <= 1, f"bad position cap {position_cap!r}")
    _require(
        isinstance(max_positions, int) and not isinstance(max_positions, bool) and max_positions >= 1,
        f"bad max positions {max_positions!r}",
    )
    with conn:
        row = _account(conn, account)
        if row is not None:
            if row["position_cap"] != position_cap or row["max_positions"] != max_positions:
                conn.execute(
                    "UPDATE accounts SET position_cap = ?, max_positions = ? WHERE name = ?",
                    (position_cap, max_positions, account),
                )
            return False
        conn.execute(
            "INSERT INTO accounts (name, cash, started_at, position_cap, max_positions) VALUES (?, ?, ?, ?, ?)",
            (account, ACCOUNT_START_CASH, _iso(now), position_cap, max_positions),
        )
        conn.execute(
            "INSERT INTO equity (account, ts, equity, cash, qqq) VALUES (?, ?, ?, ?, ?)",
            (account, _iso(now), ACCOUNT_START_CASH, ACCOUNT_START_CASH, _number(qqq)),
        )
    return True


def _limits(conn: sqlite3.Connection, account: str) -> tuple[float, int, int]:
    """An account's position cap, most open positions and most day positions. A persona keeps its own limits in
    its accounts row, and its day positions count against its one maximum."""
    row = _account(conn, account)
    cap = ACCOUNT_POSITION_CAP if row is None or row["position_cap"] is None else row["position_cap"]
    if row is None or row["max_positions"] is None:
        return cap, MAX_OPEN_POSITIONS, MAX_DAY_POSITIONS
    return cap, row["max_positions"], row["max_positions"]


def get_note(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM notes WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def set_note(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO notes (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# --- Sizing -----------------------------------------------------------------------


def _whole(amount: float, per_share: float) -> int:
    """Whole shares `amount` buys at `per_share`; 0 unless both are positive and finite."""
    if not (math.isfinite(amount) and math.isfinite(per_share) and amount > 0 and per_share > 0):
        return 0
    return math.floor(amount / per_share + _EPS)


def size_position(
    equity: float, cash: float, entry: float, stop: float, risk_fraction: float = ACCOUNT_RISK_FRACTION,
    position_cap: float = ACCOUNT_POSITION_CAP, heat: dict | None = None,
) -> Sizing:
    """A11's sizing: the fewest shares allowed by the risk budget, the position cap and the cash, and under a
    portfolio heat cap (`heat`, from portfolio_heat with a cap) the shares its room leaves.

    The risk budget is `risk_fraction` of equity: the shared 15%, or less for a half-size dip buy (A21), a
    regime-scaled buy (tracker.regime) or a persona's own risk. `position_cap` is the most of equity one position
    may take; a persona's may be less. On a tie the binding limit is cash, then the position cap, then the heat
    cap, then risk.
    """
    risk_budget = risk_fraction * equity
    risk_per_share = entry - stop
    limits = {
        "cash": _whole(cash, entry),
        "position cap": _whole(position_cap * equity, entry),
    }
    if heat is not None:
        limits["heat cap"] = _whole(heat["room"], risk_per_share)
    limits["risk"] = _whole(risk_budget, risk_per_share)
    binding = min(limits, key=limits.get)  # the first of equal limits wins: cash, then the cap, then risk
    shares = limits[binding]
    dollars_at_risk = shares * risk_per_share if shares else 0.0
    return Sizing(
        shares=shares,
        binding=binding,
        equity=equity,
        cash=cash,
        risk_budget=risk_budget,
        risk_per_share=risk_per_share,
        risk_shares=limits["risk"],
        cap_shares=limits["position cap"],
        cash_shares=limits["cash"],
        dollars_at_risk=dollars_at_risk,
        pct_at_risk=dollars_at_risk / equity if equity > 0 else 0.0,
        risk_fraction=risk_fraction,
        position_cap=position_cap,
        heat=heat,
        heat_shares=limits.get("heat cap"),
    )


def heat_line(s: Sizing) -> str | None:
    """The heat cap's sizing line, or None when the buy had none."""
    if s.heat is None:
        return None
    h = s.heat
    return (
        f"portfolio heat cap: {h['cap_fraction']:.0%} of equity = {money(h['cap'])}, less {money(h['used'])} open "
        f"and pending risk = {money(h['room'])} room → {_shares(s.heat_shares or 0)}"
    )


def sizing_lines(s: Sizing, entry: float, stop: float) -> list[str]:
    """Step 3 of the decision log: the sizing worked through, naming the binding limit."""
    heat = heat_line(s)
    return [
        f"equity at the time: {money(s.equity)}",
        f"risk budget: {round(s.risk_fraction * 100, 2):g}% = {money(s.risk_budget)}",
        f"risk per share = entry {_MINUS} stop = {money(entry)} {_MINUS} {money(stop)} = {money(s.risk_per_share)} "
        f"→ the risk limit allows {_shares(s.risk_shares)}",
        f"position cap: {s.position_cap:.0%} of equity = {money(s.position_cap * s.equity)} "
        f"→ {_shares(s.cap_shares)}",
        f"cash available: {money(s.cash)} → {_shares(s.cash_shares)}",
        *([heat] if heat else []),
        f"chosen: {_shares(s.shares)}, limited by {_BINDING_WORDS[s.binding]}",
        f"at risk: {money(s.dollars_at_risk)} ({s.pct_at_risk:.1%} of the account)",
    ]


def heat_too_small(s: Sizing) -> str | None:
    """Why a buy the heat cap cut down is skipped instead: what fits is under HEAT_MIN_FIT of what the other limits
    allow (none at all included). None when the cap left it alone or enough fits."""
    if s.heat is None or s.binding != "heat cap" or s.uncapped_shares == 0:
        return None
    if s.shares >= HEAT_MIN_FIT * s.uncapped_shares and s.shares > 0:
        return None
    h = s.heat
    return (
        f"portfolio heat {h['used'] / s.equity:.1%} of equity leaves {money(h['room'])} of risk under the "
        f"{h['cap_fraction']:.0%} cap: room for {_shares(s.shares)} of {s.uncapped_shares:,}, under the "
        f"{HEAT_MIN_FIT:.0%} a buy needs"
    )


# --- Fill rules -------------------------------------------------------------------


def _slipped(base: float, side: str, rule: str) -> tuple[float, list[str]]:
    """The fill after slippage against us, rounded to cents, with its rule and slippage lines."""
    if side == "buy":
        fill = round(base * (1 + SLIPPAGE), 2)
        slip = f"slippage +{SLIPPAGE:.2%} = {money(fill - base)} → {money(fill)}"
    else:
        fill = round(base * (1 - SLIPPAGE), 2)
        slip = f"slippage {_MINUS}{SLIPPAGE:.2%} = {money(base - fill)} → {money(fill)}"
    return fill, [f"{rule} = {money(base)}", slip]


def buy_fill(order_type: str, level: float | None, bar: Bar) -> tuple[float, list[str]] | None:
    """A buy order's fill on a bar, or None when it doesn't fill. `close_above` never fills from a bar."""
    if order_type == "trigger":
        if not bar.high >= level:
            return None
        return _slipped(max(level, bar.close), "buy", "trigger crossed; fill = max(trigger, bar close)")
    if order_type == "limit":
        if not bar.low <= level:
            return None
        return _slipped(min(level, bar.close), "buy", "limit reached; fill = min(limit, bar close)")
    if order_type == "market":
        return _slipped(bar.close, "buy", "market order; fill = bar close")
    if order_type == "close_above":
        return None  # judged on the session's close by the cycle, which turns it into a market order
    raise ValueError(f"unknown buy order type {order_type!r}")


def sell_fill(order_type: str, level: float | None, bar: Bar) -> tuple[float, list[str]] | None:
    """A sell order's fill on a bar, or None when it doesn't fill."""
    if order_type == "limit":
        if not bar.high >= level:
            return None
        return _slipped(max(level, bar.close), "sell", "limit reached; fill = max(limit, bar close)")
    if order_type == "market":
        return _slipped(bar.close, "sell", "market order; fill = bar close")
    raise ValueError(f"unknown sell order type {order_type!r}")


def exit_fill(stop: float, target: float | None, bar: Bar) -> tuple[str, float, list[str]] | None:
    """A position's stop or target on a bar: ("stop" | "target", fill, lines). The stop is checked first,
    so a bar that crosses both is a stop."""
    if bar.low <= stop:
        fill, lines = _slipped(min(stop, bar.close), "sell", "stop hit; fill = min(stop, bar close)")
        return "stop", fill, lines
    if target is not None and bar.high >= target:
        fill, lines = _slipped(max(target, bar.close), "sell", "target hit; fill = max(target, bar close)")
        return "target", fill, lines
    return None


# --- Orders -----------------------------------------------------------------------


def place_order(
    conn: sqlite3.Connection,
    account: str,
    *,
    symbol: str,
    side: str,
    style: str,
    type: str,
    price: float | None,
    stop: float | None,
    target: float | None,
    expires: str,
    session_date: date,
    reason: str,
    source: str,
    why: list[str],
    where: list[str],
    now: datetime,
    cap: float | None = None,
    risk_fraction: float | None = None,
    levels: Iterable[str] = (),
    in_play: str | None = None,
    heat_cap: float | None = None,
    position_cap: float | None = None,
    ladder: dict | None = None,
) -> int:
    """A new open order; `why` is logged now as step 1, `where` goes into step 2 when it fills.

    `levels` says where a buy's stop and target came from, in that order; at the fill each goes into step 4 after
    its level ("initial stop $95.00 = …").

    `cap` makes a buy market order a buy-now order: it is rejected when the bar closes above the cap.
    `risk_fraction` sizes the buy on a smaller risk budget than the shared ACCOUNT_RISK_FRACTION (None).
    `in_play` records why a day buy was in play, for its later invalidation check.
    `heat_cap` sizes the buy's fill under that portfolio heat cap (portfolio_heat): the Rules account's and a
    regime-aware persona's.
    `position_cap` caps this buy below the account's own cap (a discount tranche takes its share of the name cap).
    `ladder` is a discount tranche's ladder record: the levels, the shared stop and target and its tranche number.
    A discount buy may add a tranche to a name the account already holds in discount tranches.
    """
    _require(is_account(account), f"unknown account {account!r}")
    _require(side in SIDES, f"side must be buy or sell, got {side!r}")
    _require(style in STYLES, f"style must be day, trend, dip or discount, got {style!r}")
    _require(position_cap is None or (_number(position_cap) is not None and position_cap <= 1),
             f"bad position cap {position_cap!r}")
    _require(
        risk_fraction is None or (_number(risk_fraction) is not None and risk_fraction <= ACCOUNT_RISK_FRACTION),
        f"risk_fraction must be above 0 and at most {ACCOUNT_RISK_FRACTION:g}, got {risk_fraction!r}",
    )
    _require(expires in EXPIRES, f"expires must be today or gtc, got {expires!r}")
    _require(heat_cap is None or (_number(heat_cap) is not None and heat_cap <= 1), f"bad heat cap {heat_cap!r}")
    if side == "buy":
        _require(type in ORDER_TYPES, f"unknown order type {type!r}")
        _require(stop is not None, "a buy needs a stop")
    else:
        _require(type in ("market", "limit"), f"a sell is market or limit, got {type!r}")
    _require(type == "market" or price is not None, f"a {type} order needs a price")
    _require(cap is None or (side == "buy" and type == "market"), "only a buy market order takes a cap")
    with conn:
        _require(_account(conn, account) is not None, f"the {account} account has not started")
        cursor = conn.execute(
            "INSERT INTO orders (account, symbol, side, style, type, price, stop, target, cap, expires, session_date, "
            "status, reason, source, created_at, where_lines, log, risk_fraction, levels_lines, in_play, heat_cap, "
            "position_cap, ladder) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account, symbol, side, style, type, price, stop, target, cap, expires, session_date.isoformat(),
                reason, source, _iso(now), json.dumps(list(where), ensure_ascii=False),
                json.dumps([_entry(1, why, now)] if why else [], ensure_ascii=False), risk_fraction,
                json.dumps(list(levels), ensure_ascii=False), in_play, heat_cap, position_cap,
                None if ladder is None else json.dumps(ladder, ensure_ascii=False),
            ),
        )
    return cursor.lastrowid


def record_rejected(
    conn: sqlite3.Connection,
    account: str,
    *,
    symbol: str,
    reason: str,
    source: str,
    why_not: str,
    now: datetime,
    side: str = "buy",
    style: str = "",
    entry: dict | None = None,
) -> int:
    """An order that never went live, recorded with status "rejected" and a step-6 line.

    `entry` (an order as written, e.g. from Claude's file) fills in the order's levels where they are usable.
    """
    _require(is_account(account), f"unknown account {account!r}")
    entry = entry if isinstance(entry, Mapping) else {}

    def pick(key: str, allowed: tuple[str, ...]) -> str:
        value = entry.get(key)
        return value if isinstance(value, str) and value in allowed else ""

    with conn:
        cursor = conn.execute(
            "INSERT INTO orders (account, symbol, side, style, type, price, stop, target, expires, session_date, "
            "status, status_reason, reason, source, created_at, closed_at, log) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'rejected', ?, ?, ?, ?, ?, ?)",
            (
                account, symbol, side, style or pick("style", STYLES), pick("order", ORDER_TYPES),
                _number(entry.get("price")), _number(entry.get("stop")), _number(entry.get("target")),
                pick("expires", EXPIRES), now.astimezone(ET).date().isoformat(), why_not, reason, source,
                _iso(now), _iso(now), json.dumps([_entry(6, [why_not], now, "Rejected")], ensure_ascii=False),
            ),
        )
    return cursor.lastrowid


def _set_status(
    conn: sqlite3.Connection, order_id: int, status: str, why: str, now: datetime, *, lines: list[str] | None = None,
    step: int = 6, type: str | None = None, position_id: int | None = None, session_date: date | None = None,
) -> None:
    """Change an order's status; log `lines` (default: `why`) under `step` unless it filled."""
    _require(status in ORDER_STATUSES, f"unknown order status {status!r}")
    _require(type is None or type in ORDER_TYPES, f"unknown order type {type!r}")
    _require(step in STEP_TITLES, f"no decision-log step {step!r}")
    closed_at = None if status in LIVE_STATUSES else _iso(now)
    session = None if session_date is None else session_date.isoformat()
    updated = conn.execute(
        "UPDATE orders SET status = ?, status_reason = ?, closed_at = ?, type = COALESCE(?, type), "
        "position_id = COALESCE(?, position_id), session_date = COALESCE(?, session_date) WHERE id = ?",
        (status, why, closed_at, type, position_id, session, order_id),
    )
    if updated.rowcount == 0:
        raise KeyError(f"no order {order_id}")
    if status != "filled":
        title = _NOT_FILLED_TITLES.get(status) if step == 6 else None
        _append(conn, "orders", order_id, [_entry(step, lines or [why], now, title)])


def set_order_status(
    conn: sqlite3.Connection, order_id: int, status: str, why: str, now: datetime, *, step: int = 6,
    type: str | None = None, session_date: date | None = None, lines: list[str] | None = None,
) -> None:
    """Set an order's status with `why` as its reason, logged under `step` unless the order filled; `lines`
    (default: just `why`) are the logged lines.

    `type` changes the order type too, e.g. an armed close-above order becoming a market order, and
    `session_date` moves it to another session, e.g. a close-above order armed for the next one.
    """
    with conn:
        _set_status(conn, order_id, status, why, now, lines=lines, step=step, type=type, session_date=session_date)


def append_log(conn: sqlite3.Connection, order_id: int, step: int, text: str, now: datetime) -> None:
    """Add one line to an order's decision log under `step`."""
    _require(step in STEP_TITLES, f"no decision-log step {step!r}")
    with conn:
        _append(conn, "orders", order_id, [_entry(step, [text], now)])


def live_orders(conn: sqlite3.Connection, account: str | Iterable[str] | None = None) -> list[sqlite3.Row]:
    """Orders that are open or armed, oldest first: of one account, a list of them, or (None) the two accounts."""
    return _orders(conn, account, LIVE_STATUSES)


def session_orders(conn: sqlite3.Connection, account: str, session: date) -> list[sqlite3.Row]:
    """Every order of one account for one session, in any status, oldest first."""
    return conn.execute(
        "SELECT * FROM orders WHERE account = ? AND session_date = ? ORDER BY id", (account, session.isoformat())
    ).fetchall()


def _orders(
    conn: sqlite3.Connection, account: str | Iterable[str] | None, statuses: tuple[str, ...], side: str | None = None
) -> list[sqlite3.Row]:
    where, names = _scope(account)
    sql = f"SELECT * FROM orders WHERE status IN ({', '.join('?' * len(statuses))}) AND {where}"
    params: list = [*statuses, *names]
    if side is not None:
        sql += " AND side = ?"
        params.append(side)
    return conn.execute(sql + " ORDER BY id", params).fetchall()


def _order_line(order: sqlite3.Row) -> str:
    """Step 2's first line: the order type and its level ("trigger order at $286.95", "market order")."""
    if order["type"] == "market":
        return "market order" if order["cap"] is None else f"market order, up to {money(order['cap'])}"
    return f"{order['type']} order at {money(order['price'])}"


# --- Positions --------------------------------------------------------------------


def open_positions(conn: sqlite3.Connection, account: str | Iterable[str] | None = None) -> list[sqlite3.Row]:
    """Open positions, oldest first: of one account, a list of them, or (None) the two accounts."""
    where, names = _scope(account)
    return conn.execute(f"SELECT * FROM positions WHERE status = 'open' AND {where} ORDER BY id", names).fetchall()


def open_symbols(conn: sqlite3.Connection) -> set[str]:
    """Symbols with an open position in any account, the personas' included: each still needs a price."""
    return {row["symbol"] for row in conn.execute("SELECT DISTINCT symbol FROM positions WHERE status = 'open'")}


def _position(conn: sqlite3.Connection, position_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM positions WHERE id = ?", (position_id,)).fetchone()


def _on_entry_bar(position: sqlite3.Row, bar: Bar) -> bool:
    """True on the bar that opened the position: one bar can't say whether the entry or the exit came first."""
    return position["entry_bar_ts"] is not None and datetime.fromisoformat(position["entry_bar_ts"]) == bar.ts


def _close(
    conn: sqlite3.Connection, position: sqlite3.Row, fill: float, exit_reason: str, lines: list[str], now: datetime
) -> None:
    """Sell the position at `fill` and log step 5: the given lines, then the result."""
    shares, entry = position["shares"], position["entry_price"]
    pnl = round((fill - entry) * shares, 2)
    change = (fill - entry) / entry
    result = [f"P&L {_signed(pnl, money(abs(pnl)))} ({_signed(round(change, 3), f'{abs(change):.1%}')})"]
    risk = entry - position["initial_stop"]
    if risk > 0:
        r_multiple = (fill - entry) / risk
        result.append(f"{_signed(round(r_multiple, 1), f'{abs(r_multiple):.1f}R')} against the planned risk")
    result.append(_held(now - datetime.fromisoformat(position["entry_at"])))
    _add_cash(conn, position["account"], shares * fill)
    conn.execute(
        "UPDATE positions SET status = 'closed', exit_price = ?, exit_at = ?, exit_reason = ?, pnl = ? WHERE id = ?",
        (fill, _iso(now), exit_reason, pnl, position["id"]),
    )
    _append(conn, "positions", position["id"], [_entry(5, [*lines, *result], now)])


def _sell_part(conn: sqlite3.Connection, position: sqlite3.Row, fill: float, lines: list[str], now: datetime) -> None:
    """A discount tranche at its target: sell DISCOUNT_PART_SOLD of its shares at `fill` (all of them when that
    rounds to none or to every share). The part sold is recorded as its own closed position, a copy of the entry
    with those shares; the rest stays open with no target and its stop raised to the entry, to trail from there."""
    shares = position["shares"]
    sold = math.floor(shares * DISCOUNT_PART_SOLD)
    head = [f"target {money(position['target'])}: sell {DISCOUNT_PART_SOLD:.0%} of the tranche", *lines]
    if sold <= 0 or sold >= shares:
        _close(conn, position, fill, "part sale", head, now)
        return
    cursor = conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, entry_bar_ts, stop, "
        "initial_stop, target, status, entry_reason, order_id, log) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)",
        (
            position["account"], position["symbol"], position["style"], sold, position["entry_price"],
            position["entry_at"], position["entry_bar_ts"], position["stop"], position["initial_stop"],
            position["target"], position["entry_reason"], position["order_id"], position["log"],
        ),
    )
    part = _position(conn, cursor.lastrowid)
    _close(conn, part, fill, "part sale", [*head, f"sold {_shares(sold)} of {_shares(shares)}"], now)
    stop = max(position["stop"], position["entry_price"])
    conn.execute(
        "UPDATE positions SET shares = ?, target = NULL, stop = ? WHERE id = ?", (shares - sold, stop, position["id"])
    )
    _append(conn, "positions", position["id"], [_entry(4, [
        f"sold {_shares(sold)} at {money(fill)} at the target {money(position['target'])}; the other "
        f"{_shares(shares - sold)} keep going with no target, the stop raised to {money(stop)} (the entry or the "
        "stop, whichever is higher), and trail from there",
    ], now)])


def close_position(
    conn: sqlite3.Connection, position_id: int, fill: float, exit_reason: str, lines: list[str], now: datetime
) -> None:
    """Close an open position at `fill`: cash back, P&L, and step 5 of its log.

    Raises ValueError, changing nothing, when `fill` isn't a finite price above 0 (say, a NaN close).
    """
    _require(exit_reason in EXIT_REASONS, f"unknown exit reason {exit_reason!r}")
    _require(_number(fill) is not None, f"a fill must be a finite price above 0, got {fill!r}")
    with conn:
        position = _position(conn, position_id)
        _require(position is not None and position["status"] == "open", f"position {position_id} is not open")
        _close(conn, position, fill, exit_reason, lines, now)


def raise_stop(conn: sqlite3.Connection, position_id: int, new_stop: float, why: str, now: datetime) -> bool:
    """Move an open position's stop up, logging `why` as step 4. False, and nothing changes, unless it is higher."""
    with conn:
        position = _position(conn, position_id)
        if position is None or position["status"] != "open" or not new_stop > position["stop"]:
            return False
        conn.execute("UPDATE positions SET stop = ? WHERE id = ?", (float(new_stop), position_id))
        _append(conn, "positions", position_id, [_entry(4, [why], now)])
    return True


# --- Fills ------------------------------------------------------------------------


def _usable(bar: Bar) -> bool:
    """A bar that may fill: it started in a regular session and its prices are finite numbers above 0.

    Yahoo's intraday frames have NaN rows; one must never reach cash or a fill price.
    """
    return is_regular_time(bar.ts) and all(_number(p) is not None for p in (bar.open, bar.high, bar.low, bar.close))


def _as_seen(bar: Bar, since: str, what: str) -> tuple[Bar, list[str]]:
    """The bar as something that came into being at `since` may use it, with a log line when that differs.

    A bar that started earlier has a high and low from before `what` existed, so it is judged on its close only.
    """
    if bar.ts >= datetime.fromisoformat(since):
        return bar, []
    close = bar.close
    return Bar(bar.ts, close, close, close, close), [f"bar started before {what}; judged on its close only"]


def process_fills(
    conn: sqlite3.Connection, now: datetime, bars: Mapping[str, Bar], prices: Mapping[str, float],
    accounts: str | Iterable[str] | None = None,
) -> None:
    """One pass over the accounts on the latest bars: exits, then sell orders, then buy orders (oldest first).
    `accounts` is one account or a list of them; None, the two accounts.

    Only bars that started in a regular session and carry finite prices count, so nothing fills before the open
    or after the close, or on a bar with missing prices. An order or position that came into being after its
    bar started is judged on that bar's close only, never on its earlier high or low.
    """
    bars = {symbol: bar for symbol, bar in bars.items() if _usable(bar)}
    with conn:
        _exits(conn, now, bars, accounts)
        _sell_orders(conn, now, bars, accounts)
        for order in _orders(conn, accounts, ("open",), side="buy"):
            bar = bars.get(order["symbol"])
            if order["type"] == "close_above" or bar is None:
                continue
            judged, note = _as_seen(bar, order["created_at"], "the order")
            filled = buy_fill(order["type"], order["price"], judged)
            if filled is not None:
                _buy(conn, order, bar, note, *filled, prices, now)


def _exits(conn: sqlite3.Connection, now: datetime, bars: Mapping[str, Bar], accounts=None) -> None:
    """Each open position's stop and target, never on the bar that opened it."""
    for position in open_positions(conn, accounts):
        bar = bars.get(position["symbol"])
        if bar is None or _on_entry_bar(position, bar):
            continue
        judged, note = _as_seen(bar, position["entry_at"], "the position opened")
        hit = exit_fill(position["stop"], position["target"], judged)
        if hit is None:
            continue
        kind, fill, lines = hit
        if kind == "target" and position["style"] == "discount":
            _sell_part(conn, position, fill, [_bar_line(bar), *note, *lines], now)
            continue
        if kind == "target":
            reason, level = "target", position["target"]
        else:
            reason, level = ("trend stop" if position["style"] == "trend" else "stop"), position["stop"]
        _close(conn, position, fill, reason, [f"{reason} {money(level)}", _bar_line(bar), *note, *lines], now)


def _sell_orders(conn: sqlite3.Connection, now: datetime, bars: Mapping[str, Bar], accounts=None) -> None:
    """Open sell orders; one whose position has already closed (say, stopped out) is cancelled."""
    for order in _orders(conn, accounts, ("open",), side="sell"):
        held = [p for p in open_positions(conn, order["account"]) if p["symbol"] == order["symbol"]]
        if not held:
            _set_status(conn, order["id"], "cancelled", "no open position to sell", now)
            continue
        position, bar = held[0], bars.get(order["symbol"])
        if bar is None or _on_entry_bar(position, bar):
            continue
        judged, note = _as_seen(bar, order["created_at"], "the order")
        if not note:
            judged, note = _as_seen(bar, position["entry_at"], "the position opened")
        filled = sell_fill(order["type"], order["price"], judged)
        if filled is None:
            continue
        fill, fill_lines = filled
        why = [line for entry in json.loads(order["log"]) if entry["step"] == 1 for line in entry["lines"]]
        lines = [*why, _order_line(order), *json.loads(order["where_lines"]), _bar_line(bar), *note, *fill_lines]
        _close(conn, position, fill, "sell order", lines, now)
        _set_status(conn, order["id"], "filled", "", now, position_id=position["id"])


def _equity(conn: sqlite3.Connection, account: str, prices: Mapping[str, float]) -> float:
    value = _cash(conn, account)
    for position in open_positions(conn, account):
        price = _number(prices.get(position["symbol"])) or position["entry_price"]
        value += position["shares"] * price
    return value


def _price_of(order: Mapping, prices: Mapping[str, float]) -> float | None:
    """The price a live buy would fill near: its level, else (a market order) the latest price, else its cap."""
    return _number(order["price"]) or _number(prices.get(order["symbol"])) or _number(order["cap"])


def portfolio_heat(
    conn: sqlite3.Connection, account: str, prices: Mapping[str, float], cap: float | None = HEAT_CAP,
    exclude_order: int | None = None,
) -> dict:
    """The account's open risk as a fraction of its equity: the sum of (entry − stop) × shares over its open
    positions (a stop at or above the entry risks nothing), plus its pending buys.

    A pending buy has no shares yet, so it counts with the shares it would get if it filled now at its level: sized
    as the fill would size it, oldest first, each on the cash the ones before it left. `exclude_order` leaves one
    order out (the one being filled). With `cap`, the dollars of risk under the cap are `cap` and `room`.
    """
    equity, cash = _equity(conn, account, prices), _cash(conn, account)
    position_cap = _limits(conn, account)[0]
    open_risk = sum(max(p["entry_price"] - p["stop"], 0.0) * p["shares"] for p in open_positions(conn, account))
    pending = 0.0
    for order in _orders(conn, account, LIVE_STATUSES, side="buy"):
        price, stop = _price_of(order, prices), _number(order["stop"])
        if order["id"] == exclude_order or price is None or stop is None or not stop < price or cash <= 0:
            continue
        fraction = order["risk_fraction"] if order["risk_fraction"] is not None else ACCOUNT_RISK_FRACTION
        sized = size_position(equity, cash, price, stop, fraction, _order_cap(order, position_cap))
        pending += sized.dollars_at_risk
        cash -= sized.shares * price
    used = open_risk + pending
    heat = {
        "equity": equity, "open": open_risk, "pending": pending, "used": used,
        "fraction": used / equity if equity > 0 else 0.0, "cap_fraction": cap,
    }
    if cap is not None:
        heat["cap"] = cap * equity
        heat["room"] = max(cap * equity - used, 0.0)
    return heat


def heat_skip(
    conn: sqlite3.Connection, account: str, prices: Mapping[str, float], *, price: float | None, stop: float,
    risk_fraction: float, cap: float = HEAT_CAP,
) -> str | None:
    """Why a new buy at `price` (None: a market order, at the latest price) is skipped before it is placed: under
    the heat cap, with the open and pending risk already there, what would fit is under HEAT_MIN_FIT of what it
    would otherwise get. None when it may be placed (the fill sizes it under the cap again)."""
    price = _number(price)
    if price is None or not stop < price:
        return None
    heat = portfolio_heat(conn, account, prices, cap)
    sized = size_position(
        heat["equity"], _cash(conn, account), price, stop, risk_fraction, _limits(conn, account)[0], heat
    )
    return heat_too_small(sized)


def _levels_lines(stop: float, target: float | None, sources: list[str]) -> list[str]:
    """Step 4 at the fill: the initial stop and the target, each with where it came from when that is known."""
    stop_from, target_from = (list(sources) + [None, None])[:2]
    lines = [f"initial stop {money(stop)}" + (f" = {stop_from}" if stop_from else "")]
    if target is None:
        return [*lines, "no target"]
    return [*lines, f"target {money(target)}" + (f" = {target_from}" if target_from else "")]


def _order_cap(order: Mapping, account_cap: float) -> float:
    """The most of equity a buy may take: the account's cap, or the order's own when that is lower."""
    own = order["position_cap"] if "position_cap" in order.keys() else None
    return account_cap if own is None else min(account_cap, own)


def adds_tranche(order: Mapping, held: list[sqlite3.Row]) -> bool:
    """Whether a buy may add to the account's open positions in its name: a discount tranche onto discount tranches
    that haven't sold their part yet (a position whose target is gone has taken its profit, so the ladder is done)."""
    return order["style"] == "discount" and all(p["style"] == "discount" and p["target"] is not None for p in held)


def _buy(
    conn: sqlite3.Connection, order: sqlite3.Row, bar: Bar, note: list[str], fill: float, fill_lines: list[str],
    prices: Mapping[str, float], now: datetime,
) -> None:
    """Open the position for a buy order that fills on this bar, or reject it with the reason.

    `note` says when the bar was judged on its close only.
    """
    account, symbol, stop, target = order["account"], order["symbol"], order["stop"], order["target"]
    held = open_positions(conn, account)
    position_cap, max_open, max_day = _limits(conn, account)
    sizing = None
    if order["cap"] is not None and bar.close > order["cap"]:
        problem, detail = "above the buy-now cap", [f"{_bar_line(bar)}, above the buy-now cap {money(order['cap'])}"]
    else:
        detail = [_bar_line(bar), *note, *fill_lines]
        same = [p for p in held if p["symbol"] == symbol]
        names = {p["symbol"] for p in held}
        if same and not adds_tranche(order, same):
            problem = "already held"
        elif not same and len(names) >= max_open:
            problem = f"{max_open} positions already open"
        elif order["style"] == "day" and sum(p["style"] == "day" for p in held) >= max_day:
            problem = f"{max_day} day positions already open"
        elif not stop < fill:
            problem = "stop is not below the fill price"
        elif target is not None and not fill < target:
            problem = "fill is at or above the target"
        else:
            fraction = order["risk_fraction"] if order["risk_fraction"] is not None else ACCOUNT_RISK_FRACTION
            heat = None
            if order["heat_cap"] is not None:
                heat = portfolio_heat(conn, account, prices, order["heat_cap"], exclude_order=order["id"])
            sizing = size_position(
                _equity(conn, account, prices), _cash(conn, account), fill, stop, fraction,
                _order_cap(order, position_cap), heat,
            )
            problem = heat_too_small(sizing)
            if problem is not None:
                detail += sizing_lines(sizing, fill, stop)
            elif sizing.shares == 0:
                problem = "no cash" if sizing.cash_shares == 0 else "0-share size"
                detail += sizing_lines(sizing, fill, stop)
    if problem is not None:
        _set_status(conn, order["id"], "rejected", problem, now, lines=[problem, *detail])
        return
    _add_cash(conn, account, -sizing.shares * fill)
    log = json.loads(order["log"]) + [
        _entry(2, [_order_line(order), *json.loads(order["where_lines"]), _bar_line(bar), *note, *fill_lines], now),
        _entry(3, sizing_lines(sizing, fill, stop), now),
        _entry(4, _levels_lines(stop, target, json.loads(order["levels_lines"])), now),
    ]
    cursor = conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, entry_bar_ts, stop, "
        "initial_stop, target, status, entry_reason, order_id, log) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)",
        (
            account, symbol, order["style"], sizing.shares, fill, _iso(now), _iso(bar.ts), stop, stop, target,
            order["reason"], order["id"], json.dumps(log, ensure_ascii=False),
        ),
    )
    _set_status(conn, order["id"], "filled", "", now, position_id=cursor.lastrowid)


# --- Equity and the Accounts tab -------------------------------------------------


def equity_of(conn: sqlite3.Connection, account: str, prices: Mapping[str, float]) -> float:
    """Cash plus each open position at its latest price (its entry price when there is none)."""
    return _equity(conn, account, prices)


def record_equity(
    conn: sqlite3.Connection, now: datetime, prices: Mapping[str, float], accounts: Iterable[str] = ACCOUNTS
) -> None:
    """One equity row per started account (the two, or the ones named), with QQQ's latest price beside it."""
    qqq = _number(prices.get(MARKET_BENCHMARK))
    with conn:
        for account in accounts:
            if _account(conn, account) is not None:
                conn.execute(
                    "INSERT INTO equity (account, ts, equity, cash, qqq) VALUES (?, ?, ?, ?, ?)",
                    (account, _iso(now), _equity(conn, account, prices), _cash(conn, account), qqq),
                )


def _stats(trades: list[dict]) -> dict:
    pnls = [trade["pnl"] for trade in trades]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    return {
        "trades": len(pnls),
        "win_rate": len(wins) / len(pnls) if pnls else None,
        "avg_win": fmean(wins) if wins else None,
        "avg_loss": fmean(losses) if losses else None,
    }


def _max_drawdown(values: Iterable[float]) -> float:
    """The largest peak-to-trough fall as a negative fraction (0.0 when it never fell)."""
    peak, worst = None, 0.0
    for value in values:
        peak = value if peak is None else max(peak, value)
        if peak > 0:
            worst = min(worst, value / peak - 1)
    return worst


def _vs_qqq(rows: list[sqlite3.Row], total_return: float, prices: Mapping[str, float]) -> float | None:
    """The account's return minus QQQ's since the first equity row; QQQ's latest price, else the last row's."""
    quotes = [row["qqq"] for row in rows if row["qqq"] is not None]
    if len(rows) < 2 or not quotes:
        return None
    latest = _number(prices.get(MARKET_BENCHMARK)) or quotes[-1]
    return total_return - (latest / quotes[0] - 1)


def tracker_fields(position: Mapping, price: float, now: datetime | None) -> dict:
    """What the position tracker bar shows under an open position, worked out here so the page only places it:
    the R multiple against the initial risk, the distance to the stop and to the target as fractions of the
    price, the 2R level standing in for a missing target, and the time held so far."""
    entry, stop, initial, target = position["entry_price"], position["stop"], position["initial_stop"], position["target"]
    risk = entry - initial
    return {
        "r_multiple": (price - entry) / risk if risk > 0 else None,
        "to_stop": (price - stop) / price if price > 0 else None,
        "to_target": (target - price) / price if target is not None and price > 0 else None,
        "two_r": entry + 2 * (entry - stop) if target is None and entry > stop else None,
        "held": None if now is None else _held(now - datetime.fromisoformat(position["entry_at"]))[5:],
    }


def account_view(
    conn: sqlite3.Connection, account: str, prices: Mapping[str, float], now: datetime | None = None
) -> dict:
    """Everything the Accounts tab shows for one account (or a persona's), with each decision log parsed."""
    _require(is_account(account), f"unknown account {account!r}")
    row = _account(conn, account)
    started = None if row is None else datetime.fromisoformat(row["started_at"]).astimezone(ET).date()
    cash = ACCOUNT_START_CASH if row is None else row["cash"]
    equity = ACCOUNT_START_CASH if row is None else _equity(conn, account, prices)
    total_return = equity / ACCOUNT_START_CASH - 1
    rows = conn.execute("SELECT * FROM equity WHERE account = ? ORDER BY ts, rowid", (account,)).fetchall()

    positions = []
    for position in open_positions(conn, account):
        entry = position["entry_price"]
        latest = _number(prices.get(position["symbol"]))
        price = latest or entry
        pnl = round((price - entry) * position["shares"], 2)
        positions.append(
            _dict(position)
            | {"entry": entry, "price": price, "priced": latest is not None, "pnl": pnl, "pnl_pct": price / entry - 1}
            | tracker_fields(position, price, now)
        )
    trades = [
        _dict(trade) | {"pnl_pct": trade["exit_price"] / trade["entry_price"] - 1 if trade["exit_price"] else None}
        for trade in conn.execute(
            "SELECT * FROM positions WHERE account = ? AND status = 'closed' ORDER BY exit_at DESC, id DESC", (account,)
        )
    ]
    unfilled = conn.execute(
        f"SELECT * FROM orders WHERE account = ? AND status IN ({', '.join('?' * len(NOT_FILLED_STATUSES))}) "
        "ORDER BY closed_at DESC, id DESC LIMIT ?",
        (account, *NOT_FILLED_STATUSES, ACCOUNT_REJECTED_SHOWN),
    ).fetchall()
    return {
        "name": account,
        "label": LABELS.get(account, account),
        "started_on": started,
        "cash": cash,
        "equity": equity,
        "total_return": total_return,
        "vs_qqq": _vs_qqq(rows, total_return, prices),
        "max_drawdown": _max_drawdown(r["equity"] for r in rows),
        "stats": {
            "all": _stats(trades),
            **{style: _stats([t for t in trades if t["style"] == style]) for style in STYLES},
        },
        "heat": portfolio_heat(conn, account, prices) if row is not None else None,
        "positions": positions,
        "orders": [_dict(order) for order in live_orders(conn, account)],
        "trades": trades,
        "rejected": [_dict(order) for order in unfilled],
    }


def equity_series(conn: sqlite3.Connection) -> list[dict]:
    """Both accounts' equity over time with QQQ rebased to ACCOUNT_START_CASH at the first row.

    `gap_before` marks a point after more than EQUITY_GAP_MINUTES of regular-session time with no point, so the
    chart breaks there; nights and weekends alone are not gaps.
    """
    points: dict[str, dict] = {}
    rows = conn.execute(f"SELECT account, ts, equity, qqq FROM equity WHERE account {_IN_ACCOUNTS} ORDER BY ts, rowid", ACCOUNTS)
    for row in rows:
        point = points.setdefault(row["ts"], {"t": row["ts"], "rules": None, "claude": None, "qqq": None})
        point[row["account"]] = row["equity"]
        if row["qqq"] is not None:
            point["qqq"] = row["qqq"]
    series = list(points.values())
    base = next((point["qqq"] for point in series if point["qqq"] is not None), None)
    previous = None
    for point in series:
        if point["qqq"] is not None:
            point["qqq"] = point["qqq"] / base * ACCOUNT_START_CASH
        moment = datetime.fromisoformat(point["t"])
        point["gap_before"] = previous is not None and regular_minutes_between(previous, moment) > EQUITY_GAP_MINUTES
        previous = moment
    return series


def day_change(series: list[dict], account: str, equity: float, now: datetime) -> dict:
    """An account's change over its latest session, from `equity_series` points and its live `equity`.

    Once today's regular session has an equity point, the session is today's and the change is `equity` minus
    the last point at or before the previous trading day's regular close (early closes included). Before that,
    and on days the market is shut, it is the last session's: its last point at or before its own close minus
    the close before it. On the start day there is no earlier close, so the first point (the start) stands in.
    `change` and `pct` are None when a session end has no point that day, which is a gap or no history yet.
    `label` is "today" or the session's weekday ("Fri").
    """
    points = [
        (datetime.fromisoformat(p["t"]).astimezone(ET), p[account])
        for p in series
        if p.get(account) is not None and datetime.fromisoformat(p["t"]) <= now
    ]
    today = now.astimezone(ET).date()
    is_today = is_trading_day(today) and any(
        t.date() == today and REGULAR_OPEN <= t.time() <= regular_close(today) for t, _ in points
    )
    session = today if is_today else previous_trading_day(today)
    end = equity if is_today else _close_point(points, session)
    base = _close_point(points, previous_trading_day(session))
    if base is None and points and points[0][0].date() == session:
        base = points[0][1]
    change = None if end is None or base is None else end - base
    return {
        "change": change,
        "pct": None if change is None or not base else change / base,
        "session": session,
        "is_today": is_today,
        "label": "today" if is_today else f"{session:%a}",
    }


def _close_point(points: list[tuple[datetime, float]], day: date) -> float | None:
    """The last equity at or before `day`'s regular close, when it falls on `day` itself; None otherwise."""
    close = datetime.combine(day, regular_close(day), tzinfo=ET)
    found = [(t, value) for t, value in points if t <= close]
    return found[-1][1] if found and found[-1][0].date() == day else None
