"""The Claude account's orders (addendum A11): the schema, validation, the hand-over file and applying it.

The research run never writes the accounts database. It validates Claude's orders file with `validate_orders`
and hands the result over in data/orders.pending.json (`write_pending`). The server's loop, the database's only
writer, applies that file at its next cycle (`apply_pending`): it replaces all of the Claude account's unfilled
orders, so an empty list cancels them.

Shorts: a buy entry with `"side": "short"` is a sell-short entry (its stop above the entry, its target below), and
`"action": "cover"` buys a short back. A short's stop can only be lowered, as a long's can only be raised. Shorts
are never on leveraged or inverse funds and never dip buys. An entry without `side` is a long.
"""

import json
import logging
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from sqlite3 import Connection, Row

from tracker.accounts import (
    EXPIRES,
    live_orders,
    open_positions,
    place_order,
    raise_stop,
    record_rejected,
    set_order_status,
)
from tracker.config import (
    CLAUDE_FOLLOWS_PLAN_WITHIN,
    MAX_ORDER_ENTRIES,
    ORDER_ENTRY_TEXT_CHARS,
    ORDER_REASON_MAX_CHARS,
    Ticker,
)
from tracker.market import ET, format_pt_time, is_trading_day, next_trading_day, regular_close
from tracker.plans import money

# The styles Claude's orders may use: discount ladders are the rule accounts' (several tranches per name).
STYLES = ("day", "trend", "dip")
from tracker.snapshot import atomic_write_text, replace_with_retry

log = logging.getLogger(__name__)

ACCOUNT = "claude"
PENDING_FILE = "orders.pending.json"
BAD_FILE = "orders.pending.bad.json"
APPLYING_FILE = "orders.applying.json"  # the hand-over file once the loop has claimed it
ACTIONS = ("buy", "sell", "update_stop", "cover")
ENTRY_SIDES = ("long", "short")
BUY_ORDERS = ("market", "limit", "trigger")
SELL_ORDERS = ("market", "limit")
NUMBER_FIELDS = ("price", "stop", "target")
ENTRY_KEYS = ("symbol", "action", "side", "style", "order", "price", "stop", "target", "expires", "reason")
PRICE_REQUIRED = "price is required for a limit or trigger order"
TOO_MANY = f"too many entries (limit {MAX_ORDER_ENTRIES})"
STALE = "expired before the server saw it"
_MINUS = "−"  # the minus sign shown to the user
_EPS = 1e-9  # float tolerance when a level sits exactly on the "followed" limit


class _Dropped(Exception):
    """An entry that fails a check; the message is the reason recorded for it."""


# --- Small helpers ----------------------------------------------------------------


def _positive(value) -> float | None:
    """A finite number above 0 as a float, else None: strings, bools, NaN, infinities and negatives are not."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:  # a whole number too large for a float
        return None
    return number if math.isfinite(number) and number > 0 else None


def _text(value: str, limit: int) -> str:
    """Text cut to `limit` characters and safe to store: a lone surrogate (valid JSON) can't go into SQLite."""
    return value[:limit].encode("utf-8", "replace").decode("utf-8")


def _reason(value) -> str:
    """Claude's reason as kept: "" when it isn't a string, else its first ORDER_REASON_MAX_CHARS characters."""
    return _text(value, ORDER_REASON_MAX_CHARS) if isinstance(value, str) else ""


def _brief(value, limit: int):
    """A value from Claude's file as a dropped entry keeps it: None, bools, finite floats and short whole numbers
    as they are; anything else as text (NaN as "NaN", a list as its JSON) cut to `limit` characters."""
    if value is None or isinstance(value, bool) or (isinstance(value, float) and math.isfinite(value)):
        return value
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    if isinstance(value, int) and len(text) <= limit:
        return value
    return _text(text, limit)


def _shortened(entry):
    """A dropped entry as written, cut down to keep and show: only the schema's keys, long text cut."""
    if not isinstance(entry, dict):
        return _brief(entry, ORDER_REASON_MAX_CHARS)
    return {
        key: _brief(entry[key], ORDER_REASON_MAX_CHARS if key == "reason" else ORDER_ENTRY_TEXT_CHARS)
        for key in ENTRY_KEYS
        if key in entry
    }


def _stop_problem(stop: float, current: float, price: float | None, short: bool = False) -> str | None:
    """Why a stop can't be moved to `stop`, or None when it can; an unknown price isn't checked. A long's stop
    only moves up and stays below the price; a short's only moves down and stays above it."""
    if short:
        if not stop < current:
            return "a short's stop can only move down"
        if price is not None and not stop > price:
            return "a short's stop must be above the current price"
        return None
    if not stop > current:
        return "a stop can only move up"
    if price is not None and not stop < price:
        return "stop must be below the current price"
    return None


def _signed_money(value: float) -> str:
    """A change in dollars with + or the minus sign shown to the user, e.g. "+$1.20", "−$0.50"."""
    return f"{_MINUS if round(value, 2) < 0 else '+'}{money(abs(value))}"


def _claude_line(reason: str) -> str:
    return f"Claude: {reason}" if reason else "Claude gave no reason"


# --- Validation (the research run) ------------------------------------------------


def parse_orders_text(text: str) -> list | None:
    """Claude's orders file parsed, when it is a JSON list; else None."""
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


def validate_orders(
    raw: list, *, tickers: Mapping[str, Ticker], held: Mapping[str, float], prices: Mapping[str, float],
    shorts: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[dict], list[dict]]:
    """Claude's entries checked against A11's schema: (valid entries, normalised; dropped entries with reasons).

    `tickers` is the watchlist by symbol, `held` maps each of the Claude account's open positions to its current
    stop, and `prices` holds the latest prices. A field set to null counts as missing. Entries past the
    MAX_ORDER_ENTRIES-th are dropped unread, and each dropped one is kept as written, shortened. `shorts` names
    the held positions that are shorts.
    """
    valid, dropped, bought = [], [], set()
    for index, entry in enumerate(raw):
        try:
            if index >= MAX_ORDER_ENTRIES:
                raise _Dropped(TOO_MANY)
            order = _normalised(entry, tickers, held, prices, bought, shorts)
        except _Dropped as drop:
            dropped.append({"entry": _shortened(entry), "reason": str(drop)})
            continue
        if order["action"] == "buy":
            bought.add(order["symbol"])
        valid.append(order)
    return valid, dropped


def _normalised(entry, tickers: Mapping[str, Ticker], held: Mapping[str, float], prices: Mapping[str, float],
                bought: set[str], shorts=frozenset()) -> dict:
    """One entry as the hand-over file keeps it; raises _Dropped with the reason when a check fails."""
    if not isinstance(entry, dict):
        raise _Dropped("not an object")
    symbol = entry.get("symbol")
    if not isinstance(symbol, str) or (symbol not in tickers and symbol not in held):
        raise _Dropped("unknown symbol")
    action = entry.get("action")
    if action not in ACTIONS:
        raise _Dropped("action must be buy, sell, cover or update_stop")
    numbers = {}
    for field in NUMBER_FIELDS:
        value = entry.get(field)
        numbers[field] = None if value is None else _positive(value)
        if value is not None and numbers[field] is None:
            raise _Dropped(f"{field} must be a positive number")
    reason = _reason(entry.get("reason"))
    latest = _positive(prices.get(symbol))
    if action == "update_stop":
        return _stop_update(symbol, numbers["stop"], reason, held, latest, symbol in shorts)
    if action in ("sell", "cover"):
        if symbol in held and (action == "cover") != (symbol in shorts):
            raise _Dropped("a sell closes a long; cover a short" if action == "sell" else "no open short to cover")
        return _sell(entry, symbol, numbers["price"], reason, held, action)
    return _buy(entry, symbol, numbers, reason, tickers.get(symbol), held, latest, bought)


def _stop_update(symbol: str, stop: float | None, reason: str, held: Mapping[str, float],
                 latest: float | None, short: bool = False) -> dict:
    """A stop update for an open position: a long's up only and below the latest price when that is known, a
    short's down only and above it."""
    if symbol not in held:
        raise _Dropped("no open position")
    if stop is None:
        raise _Dropped("stop must be a positive number")
    if problem := _stop_problem(stop, held[symbol], latest, short):
        raise _Dropped(problem)
    return {"symbol": symbol, "action": "update_stop", "stop": stop, "reason": reason}


def _sell(entry: dict, symbol: str, price: float | None, reason: str, held: Mapping[str, float],
          action: str = "sell") -> dict:
    """A sell closes a long, a cover buys a short back; it takes the position's style when it is applied. It lasts
    until filled unless Claude wrote `"expires": "today"`."""
    if symbol not in held:
        raise _Dropped("no open short to cover" if action == "cover" else "no open position to sell")
    order = entry.get("order")
    if order not in SELL_ORDERS:
        raise _Dropped(f"a {action} must be market or limit")
    if order == "limit" and price is None:
        raise _Dropped(PRICE_REQUIRED)
    return {
        "symbol": symbol, "action": action, "side": "short" if action == "cover" else "long", "style": None,
        "order": order,
        "price": price if order == "limit" else None, "stop": None, "target": None,
        "expires": "today" if entry.get("expires") == "today" else "gtc", "reason": reason,
    }


def _buy(entry: dict, symbol: str, numbers: dict, reason: str, ticker: Ticker | None, held: Mapping[str, float],
         latest: float | None, bought: set[str]) -> dict:
    """A buy's checks, in A11's order. Its entry is the limit or trigger price, or the latest price for a market
    order; with no latest price, the fill checks the stop instead."""
    style, order = entry.get("style"), entry.get("order")
    side = entry.get("side", "long")
    if side is None:
        side = "long"
    if side not in ENTRY_SIDES:
        raise _Dropped("side must be long or short")
    short = side == "short"
    if style not in STYLES:
        raise _Dropped("style must be day, trend or dip")
    if order not in BUY_ORDERS:
        raise _Dropped("order must be market, limit or trigger")
    price, stop, target = numbers["price"], numbers["stop"], numbers["target"]
    if order != "market" and price is None:
        raise _Dropped(PRICE_REQUIRED)
    if stop is None:
        raise _Dropped("stop is required for a short" if short else "stop is required for a buy")
    entry_price = latest if order == "market" else price
    if short:
        if style == "dip":
            raise _Dropped("dip buys are long only")
        if ticker is not None and ticker.kind == "leveraged":
            raise _Dropped("leveraged and inverse funds are never shorted")
        if entry_price is not None and not stop > entry_price:
            raise _Dropped("a short's stop must be above the entry")
        if entry_price is not None and target is not None and not target < entry_price:
            raise _Dropped("a short's target must be below the entry")
    if not short and entry_price is not None and not stop < entry_price:
        raise _Dropped("stop must be below the entry")
    if not short and entry_price is not None and target is not None and not target > entry_price:
        raise _Dropped("target must be above the entry")
    if entry.get("expires") not in EXPIRES:
        raise _Dropped("expires must be today or gtc")
    if style != "day" and ticker is not None and ticker.kind == "leveraged":
        raise _Dropped("leveraged funds are day trades only")
    if symbol in held:
        raise _Dropped("already held")
    if symbol in bought:
        raise _Dropped("duplicate buy")
    return {
        "symbol": symbol, "action": "buy", "side": side, "style": style, "order": order,
        "price": None if order == "market" else price, "stop": stop, "target": target,
        "expires": "today" if style == "day" else entry["expires"], "reason": reason,
    }


def orders_session_date(now: datetime) -> date:
    """The session a research run's orders are for: today (ET) before a trading day's regular close, else the
    next trading day."""
    et = now.astimezone(ET)
    today = et.date()
    if is_trading_day(today) and et.time() < regular_close(today):
        return today
    return next_trading_day(today)


# --- The hand-over file -----------------------------------------------------------


def write_pending(
    data_dir: Path, *, valid: list[dict], dropped: list[dict], started_at: datetime, model: str,
    session_date: date, plans: Mapping[str, dict],
) -> None:
    """Hand a research run's validated orders to the loop, replacing any earlier file the loop hasn't applied.

    `plans` maps each style to the snapshot's plans (and "short", "day_short" to its short plans); only the valid
    entries' symbols are kept, so the loop can log each order against the rule plan at the time of the run.
    """
    if started_at.tzinfo is None:
        raise ValueError("started_at must be timezone-aware")
    symbols = {entry["symbol"] for entry in valid}
    data = {
        "started_at": started_at.astimezone(ET).isoformat(timespec="seconds"),
        "model": model,
        "session_date": session_date.isoformat(),
        "valid": valid,
        "dropped": dropped,
        "plans": {
            style: {symbol: plan for symbol, plan in (plans.get(style) or {}).items() if symbol in symbols}
            for style in dict.fromkeys([*STYLES, *plans])
        },
    }
    atomic_write_text(Path(data_dir) / PENDING_FILE, json.dumps(data, indent=1))


@dataclass(frozen=True)
class _Handover:
    """A hand-over file, read."""

    started_at: datetime
    source: str  # "research <started_at as written>", the source of every order it places
    model: str
    session_date: date
    valid: list[dict]
    dropped: list[dict]
    plans: dict

    @property
    def run_time(self) -> str:
        return f"{format_pt_time(self.started_at)} PT"


def _read_handover(text: str) -> _Handover:
    """The hand-over file's contents; ValueError, KeyError or TypeError when it isn't one."""
    data = json.loads(text)
    started_at = datetime.fromisoformat(data["started_at"])
    handover = _Handover(
        started_at=started_at,
        source=f"research {data['started_at']}",
        model=data["model"],
        session_date=date.fromisoformat(data["session_date"]),
        valid=data["valid"],
        dropped=data["dropped"],
        plans=data["plans"],
    )
    lists = (handover.valid, handover.dropped)
    if (
        started_at.tzinfo is None
        or not isinstance(handover.model, str)
        or not isinstance(handover.plans, dict)
        or not all(isinstance(items, list) and all(isinstance(item, dict) for item in items) for items in lists)
    ):
        raise ValueError("not an orders hand-over file")
    return handover


# --- Applying it (the loop) -------------------------------------------------------


def apply_pending(conn: Connection, data_dir: Path, now: datetime, prices: Mapping[str, float]) -> bool:
    """Apply a research run's hand-over file, if there is one, then delete it; True when a file was applied.

    The file is first claimed, renamed to APPLYING_FILE, so a newer one a research run writes meanwhile is kept
    for the next cycle; a claimed file an interrupted cycle left behind is applied first. One that can't be
    claimed or opened yet waits for the next cycle.

    Every live Claude order is cancelled, replaced by the file's valid entries, each re-checked against the
    account as it is now. Every rejection, and every entry the run dropped, is recorded as a rejected order,
    except the entries past MAX_ORDER_ENTRIES: those are one rejected order however many there were. A file that
    can't be read as a hand-over file is set aside as BAD_FILE.
    """
    pending, claimed = Path(data_dir) / PENDING_FILE, Path(data_dir) / APPLYING_FILE
    applied = claimed.exists() and _apply_claimed(conn, claimed, now, prices)
    if not pending.exists():
        return applied
    try:
        os.replace(pending, claimed)
    except OSError as exc:
        log.warning("Claude's orders file can't be claimed yet: %s", exc)
        return applied
    return _apply_claimed(conn, claimed, now, prices) or applied


def _apply_claimed(conn: Connection, path: Path, now: datetime, prices: Mapping[str, float]) -> bool:
    """Apply the claimed hand-over file at `path`, then delete it; True when it was applied."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        log.warning("Claude's orders file can't be read yet: %s", exc)
        return False
    try:
        handover = _read_handover(text)
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        log.warning("Claude's orders file is not a hand-over file, set aside as %s: %s", BAD_FILE, exc)
        try:
            replace_with_retry(path, path.with_name(BAD_FILE))
        except OSError as rename_exc:
            log.warning("Claude's unreadable orders file could not be set aside: %s", rename_exc)
        return False

    replaced = f"replaced by the research run of {handover.run_time}"
    for order in live_orders(conn, ACCOUNT):
        set_order_status(conn, order["id"], "cancelled", replaced, now)
    stale = handover.session_date < orders_session_date(now)
    for entry in handover.valid:
        _guarded(_apply_entry, conn, handover, entry, now, stale, prices)
    too_many = 0
    for drop in handover.dropped:
        if drop.get("reason") == TOO_MANY:
            too_many += 1
        else:
            _guarded(_record_dropped, conn, handover, drop, now)
    if too_many:
        record_rejected(
            conn, ACCOUNT, symbol="?", reason="", source=handover.source,
            why_not=f"{too_many:,} more entries dropped: {TOO_MANY}", now=now,
        )
    path.unlink(missing_ok=True)
    return True


def _guarded(apply: Callable, conn: Connection, handover: _Handover, item: dict, *args) -> None:
    """Apply one entry. One that raises is logged and skipped, so it never stops the rest, or the cycle with its
    fills and exits."""
    try:
        apply(conn, handover, item, *args)
    except Exception:
        log.exception("an entry of Claude's orders file was not applied: %.200r", item)


def _position(conn: Connection, symbol: str) -> Row | None:
    """The Claude account's open position in `symbol`, if it has one."""
    return next((position for position in open_positions(conn, ACCOUNT) if position["symbol"] == symbol), None)


def _side(entry: Mapping) -> str:
    """The side a rejected entry is recorded with: a stop update is a sell-side order (a cover for a short), and a
    short entry is a "short"."""
    action, short = entry.get("action"), entry.get("side") == "short"
    if action == "cover" or (action == "update_stop" and short):
        return "cover"
    if action in ("sell", "update_stop"):
        return "sell"
    return "short" if short else "buy"


def _order_side(entry: Mapping) -> str:
    """The engine side of a valid entry: buy, short, sell or cover."""
    if entry["action"] == "buy":
        return "short" if entry.get("side") == "short" else "buy"
    return entry["action"]


def _is_short(position: Row | None) -> bool:
    return position is not None and "side" in position.keys() and position["side"] == "short"


def _apply_entry(
    conn: Connection, handover: _Handover, entry: dict, now: datetime, stale: bool, prices: Mapping[str, float]
) -> None:
    """Place one valid entry, or record why the account as it is now rejects it."""
    symbol, action = entry["symbol"], entry["action"]
    position = _position(conn, symbol)
    style = entry["style"] if action == "buy" else (position["style"] if position is not None else "")
    if action == "update_stop":
        problem = "no open position" if position is None else _stop_problem(
            entry["stop"], position["stop"], _positive(prices.get(symbol)), _is_short(position)
        )
    elif entry["expires"] == "today" and stale:
        problem = STALE
    elif action == "buy" and position is not None:
        problem = "already held"
    elif action == "sell" and (position is None or _is_short(position)):
        problem = "no open position to sell" if position is None else "a sell closes a long; cover a short"
    elif action == "cover" and not _is_short(position):
        problem = "no open short to cover"
    else:
        problem = None
    if problem is not None:
        record_rejected(
            conn, ACCOUNT, symbol=symbol, reason=entry["reason"], source=handover.source, why_not=problem, now=now,
            side=_side(entry), style=style, entry=entry,
        )
    elif action == "update_stop":
        moved = "lowered" if _is_short(position) else "raised"
        why = (
            f"{now.astimezone(ET).date().isoformat()}: stop {moved} {money(position['stop'])} → "
            f"{money(entry['stop'])} ({_claude_line(entry['reason'])})"
        )
        raise_stop(conn, position["id"], entry["stop"], why, now)
    else:
        place_order(
            conn, ACCOUNT, symbol=symbol, side=_order_side(entry), style=style, type=entry["order"], price=entry["price"],
            stop=entry["stop"], target=entry["target"], expires=entry["expires"],
            session_date=handover.session_date, reason=entry["reason"], source=handover.source,
            why=_why(handover, entry), where=[_where(entry)], now=now,
            levels=["Claude's stop", "Claude's target"] if action == "buy" else [],
        )


def _record_dropped(conn: Connection, handover: _Handover, drop: dict, now: datetime) -> None:
    """An entry the research run dropped, recorded as a rejected order with the run's reason."""
    entry = drop.get("entry") if isinstance(drop.get("entry"), dict) else {}
    symbol = entry.get("symbol")
    record_rejected(
        conn, ACCOUNT, symbol=symbol if isinstance(symbol, str) and symbol.strip() else "?",
        reason=_reason(entry.get("reason")), source=handover.source,
        why_not=f"invalid in Claude's orders file: {drop.get('reason')}", now=now, side=_side(entry), entry=entry,
    )


# --- The decision log -------------------------------------------------------------


def _why(handover: _Handover, entry: dict) -> list[str]:
    """Step 1 of a Claude order: Claude's reason verbatim, a buy against the rule plan, and the research run."""
    lines = [_claude_line(entry["reason"])]
    if entry["action"] == "buy":
        key = entry["style"]
        if entry.get("side") == "short":
            key = "day_short" if key == "day" else "short"
        lines += _against_plan(entry, (handover.plans.get(key) or {}).get(entry["symbol"]))
    return [*lines, f"Research run: {handover.run_time}, {handover.model}"]


def _against_plan(entry: dict, plan: dict | None) -> list[str]:
    """The rule plan for the same ticker and style at the time of the run, and whether Claude followed it,
    adjusted it (by how much) or acted without one; a stale plan, from an earlier session, is never followed.
    A market order is compared on its stop only."""
    if not isinstance(plan, dict):
        return ["Claude acted without a rule plan"]
    stale = " (stale: from an earlier session)" if plan.get("stale") else ""
    lines = [f"Rule plan at the time: {plan.get('line') or plan.get('headline')}{stale}"]
    if stale:
        return [*lines, "Claude acted without a current rule plan"]
    levels = {"entry": (entry["price"], plan.get("entry")), "stop": (entry["stop"], plan.get("stop"))}
    if entry["order"] == "market":
        del levels["entry"]
    if plan.get("status") != "ok" or any(_positive(planned) is None for _, planned in levels.values()):
        return [*lines, "Claude acted without a rule plan"]
    if all(abs(mine - planned) <= CLAUDE_FOLLOWS_PLAN_WITHIN * planned + _EPS for mine, planned in levels.values()):
        return [*lines, "Claude followed the rule plan"]
    changes = ", ".join(f"{name} {_signed_money(mine - planned)}" for name, (mine, planned) in levels.items())
    return [*lines, f"Claude adjusted the rule plan: {changes}"]


def _where(entry: dict) -> str:
    """Where a Claude order's level came from, for step 2 at the fill."""
    kind = "sell-short " if entry.get("side") == "short" and entry["action"] == "buy" else ""
    if entry["order"] == "market":
        return f"{kind}market order from Claude"
    return f"Claude's {kind}{entry['order']} {money(entry['price'])}"
