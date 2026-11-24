"""Setup invalidation and expiry of the Rules account's unfilled buys, checked each regular cycle before fills.

A day or dip trigger/limit order keeps its levels until it fills, but the setup behind it can break first. Each
open one is cancelled when, on the current snapshot:

1. the latest bar's close is at or below the order's stop;
2. (an Up-case day limit) the symbol's day plan has turned to the Down case: VWAP trend reversed;
3. (a day order in play on volume alone) RVOL has fallen under INVALIDATE_RVOL_BELOW;
4. a headline naming the ticker, published after the order, scores INVALIDATE_HEADLINE_COMPOUND or worse.

A sell-short order is the mirror: cancelled when the latest close rallies to or through its stop (above the
entry), when a day short's plan has turned to the Up case, when its volume dried up, or when a headline naming the
ticker scores INVALIDATE_HEADLINE_POSITIVE or better. Every unfilled short, trend ones included, gets the stop and
headline checks.

One still open ORDER_STALE_MINUTES after it was placed expires (rules_account may then order the pick again).
An unfilled trend limit or discount tranche limit gets check 4 only; close-above triggers and Claude's orders are never touched. A check
whose input isn't a finite number is skipped and logged, never a reason to cancel.
"""

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta
from sqlite3 import Connection, Row

from tracker.accounts import Bar, live_orders, set_order_status
from tracker.config import (
    INVALIDATE_HEADLINE_COMPOUND,
    INVALIDATE_HEADLINE_POSITIVE,
    INVALIDATE_RVOL_BELOW,
    ORDER_STALE_MINUTES,
    PLAN_SLOPE_PER_HOUR,
    ConfigError,
    Ticker,
    load_settings,
)
from tracker.market import format_pt_time
from tracker.news import names_ticker
from tracker.plans import money
from tracker.rules_account import ACCOUNT, STALE_REASON, _finite, _row

__all__ = ["STALE_REASON", "review_orders"]

log = logging.getLogger(__name__)

_MINUS = "−"  # the minus sign shown to the user
Found = tuple[str, list[str]] | None  # a check's verdict: (reason, decision-log lines), or None to keep the order


def _signed_pct(value: float) -> str:
    return f"{value:+.1%}".replace("-", _MINUS)


def _number(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}".replace("-", _MINUS)


# --- The checks ---------------------------------------------------------------------


def _below_stop(order: Row, bars: Mapping[str, Bar]) -> Found:
    """Check 1: the latest regular bar closed at or below the order's stop."""
    bar, stop = bars.get(order["symbol"]), _finite(order["stop"])
    if bar is None:
        return None  # no fresh bar this cycle: nothing to judge
    price = _finite(bar.close)
    if price is None or stop is None:
        log.warning("%s: order %s's stop check skipped, its price or stop isn't a number", order["symbol"], order["id"])
        return None
    if price > stop:
        return None
    reason = f"invalidated: price {money(price)} fell to/below the setup's stop {money(stop)} before filling"
    detail = f"the {format_pt_time(bar.ts)} PT bar closed at {money(price)}, at or below the stop {money(stop)}"
    return reason, [reason, detail]


def _above_stop(order: Row, bars: Mapping[str, Bar]) -> Found:
    """Check 1 for a short: the latest regular bar closed at or above the short's stop."""
    bar, stop = bars.get(order["symbol"]), _finite(order["stop"])
    if bar is None:
        return None
    price = _finite(bar.close)
    if price is None or stop is None:
        log.warning("%s: short %s's stop check skipped, its price or stop isn't a number", order["symbol"], order["id"])
        return None
    if price < stop:
        return None
    reason = f"invalidated: price {money(price)} rallied to/through the short's stop {money(stop)} before filling"
    detail = f"the {format_pt_time(bar.ts)} PT bar closed at {money(price)}, at or above the stop {money(stop)}"
    return reason, [reason, detail]


def _vwap_turned_up(order: Row, meta: dict) -> Found:
    """Check 2 for a day short at a limit (a failed VWAP retest): the day plan is now the Up case."""
    if order["style"] != "day" or order["type"] != "limit":
        return None
    raw = (meta.get("day_plans") or {}).get(order["symbol"])
    if not isinstance(raw, dict) or raw.get("stale") or raw.get("kind") != "up":
        return None
    slope = _finite((raw.get("inputs") or {}).get("slope"))
    if slope is None or not slope > PLAN_SLOPE_PER_HOUR:
        return None
    reason = f"invalidated: VWAP trend turned up (slope {_signed_pct(slope)}/h)"
    return reason, [reason, f"the day plan is now the Up case: slope {_signed_pct(slope)}/h and above VWAP"]


def _vwap_reversed(order: Row, meta: dict) -> Found:
    """Check 2, for an Up-case pullback limit: the day plan is now the Down case (slope and price below VWAP)."""
    if order["style"] != "day" or order["type"] != "limit":
        return None
    symbol = order["symbol"]
    raw = (meta.get("day_plans") or {}).get(symbol)
    if not isinstance(raw, dict) or raw.get("stale") or raw.get("kind") != "down":
        return None
    inputs = raw.get("inputs") or {}
    slope, vwap = _finite(inputs.get("slope")), _finite(inputs.get("vwap"))
    if slope is None or vwap is None:
        log.warning("%s: order %s's VWAP-trend check skipped, its slope or VWAP isn't a number", symbol, order["id"])
        return None
    if not slope < -PLAN_SLOPE_PER_HOUR:
        return None
    price = _finite(_row(meta.get("day"), symbol).get("price"))
    where = f"the price {money(price)} below VWAP {money(vwap)}" if price is not None else f"below VWAP {money(vwap)}"
    reason = f"invalidated: VWAP trend reversed (slope {_signed_pct(slope)}/h)"
    detail = (
        f"the day plan is now the Down case: slope {_signed_pct(slope)}/h, "
        f"under {_signed_pct(-PLAN_SLOPE_PER_HOUR)}/h, and {where}"
    )
    return reason, [reason, detail]


def _volume_dried_up(order: Row, meta: dict) -> Found:
    """Check 3, for a day order in play on volume alone: RVOL has fallen under INVALIDATE_RVOL_BELOW."""
    if order["style"] != "day" or order["in_play"] != "volume":
        return None
    rvol = _finite(_row(meta.get("day"), order["symbol"]).get("rvol"))
    if rvol is None:
        log.warning("%s: order %s's volume check skipped, RVOL isn't a number", order["symbol"], order["id"])
        return None
    if rvol >= INVALIDATE_RVOL_BELOW:
        return None
    reason = f"invalidated: volume dried up (RVOL {_number(rvol)})"
    return reason, [reason, f"in play on volume alone; RVOL now {_number(rvol)}, under {INVALIDATE_RVOL_BELOW:.1f}"]


def _negative_headline(order: Row, meta: dict, ticker: Ticker, positive: bool = False) -> Found:
    """Check 4: the most negative headline naming the ticker, published after the order, at or under the cutoff;
    with `positive` (a short), the most positive one at or over INVALIDATE_HEADLINE_POSITIVE."""
    created = datetime.fromisoformat(order["created_at"])
    sign = -1 if positive else 1  # judge a short's headlines turned round
    worst = None
    for raw in (meta.get("headlines") or {}).get(order["symbol"]) or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("title"), str):
            continue
        try:
            published = datetime.fromisoformat(raw.get("published"))
        except (TypeError, ValueError):
            log.warning("%s: a headline with no usable time was skipped", order["symbol"])
            continue
        if published <= created or not names_ticker(raw["title"], ticker):
            continue
        compound = _finite(raw.get("compound"))
        if compound is None:
            log.warning("%s: headline %r skipped, its sentiment isn't a number", order["symbol"], raw["title"])
            continue
        cutoff = -INVALIDATE_HEADLINE_POSITIVE if positive else INVALIDATE_HEADLINE_COMPOUND
        if sign * compound <= cutoff and (worst is None or sign * compound < sign * worst[0]):
            worst = (compound, published, raw)
    if worst is None:
        return None
    compound, published, raw = worst
    reason = f"invalidated: {'positive' if positive else 'negative'} headline '{raw['title']}'"
    source = raw.get("source") if isinstance(raw.get("source"), str) and raw.get("source") else "a headline"
    detail = (
        f"{source}, published {format_pt_time(published)} PT, after the order; sentiment {_number(compound)}, "
        + (f"at or over {_number(INVALIDATE_HEADLINE_POSITIVE, 1)}" if positive
           else f"at or under {_number(INVALIDATE_HEADLINE_COMPOUND, 1)}")
    )
    return reason, [reason, detail]


# --- The review ---------------------------------------------------------------------


def _tickers() -> dict[str, Ticker]:
    """The watchlist's tickers by symbol, for matching headlines; {} when the watchlist can't be read."""
    try:
        return {t.symbol: t for t in load_settings().tickers}
    except ConfigError:
        log.warning("the watchlist could not be read; headlines are matched on the symbol alone")
        return {}


def _ticker(tickers: Mapping[str, Ticker], symbol: str) -> Ticker:
    return tickers.get(symbol) or Ticker(symbol=symbol, name=symbol, kind="stock", news_query=symbol, aliases=())


def _verdict(order: Row, meta: dict, bars: Mapping[str, Bar], ticker: Ticker) -> Found:
    """The first check that cancels the order, in rule order; a check that raises is logged and passes."""
    if order["side"] == "short":
        checks = [lambda: _above_stop(order, bars)]
        if order["style"] == "day":
            checks += [lambda: _vwap_turned_up(order, meta), lambda: _volume_dried_up(order, meta)]
        checks.append(lambda: _negative_headline(order, meta, ticker, positive=True))
    elif order["style"] in ("trend", "discount"):
        checks = [lambda: _negative_headline(order, meta, ticker)]
    else:
        checks = [
            lambda: _below_stop(order, bars),
            lambda: _vwap_reversed(order, meta),
            lambda: _volume_dried_up(order, meta),
            lambda: _negative_headline(order, meta, ticker),
        ]
    for check in checks:
        try:
            found = check()
        except Exception:
            log.exception("%s: an invalidation check on order %s failed", order["symbol"], order["id"])
            continue
        if found is not None:
            return found
    return None


def _reviewed(order: Row) -> bool:
    """Whether the review looks at the order: an open Rules buy, day or dip at a trigger or limit, or a trend limit."""
    if order["status"] != "open" or order["side"] not in ("buy", "short"):
        return False
    if order["side"] == "short":
        return order["type"] in ("trigger", "limit")
    if order["style"] in ("day", "dip"):
        return order["type"] in ("trigger", "limit")
    return order["style"] in ("trend", "discount") and order["type"] == "limit"


def review_orders(
    conn: Connection, now: datetime, meta: dict, bars: Mapping[str, Bar], tickers: Mapping[str, Ticker] | None = None
) -> None:
    """Cancel each reviewed order whose setup broke, else expire a day or dip one left unfilled too long."""
    orders = [order for order in live_orders(conn, ACCOUNT) if _reviewed(order)]
    if not orders:
        return
    if tickers is None:
        tickers = _tickers() if meta.get("headlines") else {}
    stale_after = timedelta(minutes=ORDER_STALE_MINUTES)
    for order in orders:
        found = _verdict(order, meta, bars, _ticker(tickers, order["symbol"]))
        if found is not None:
            reason, lines = found
            set_order_status(conn, order["id"], "cancelled", reason, now, lines=lines)
            continue
        created = datetime.fromisoformat(order["created_at"])
        if order["style"] in ("day", "dip") and now - created >= stale_after:
            detail = f"placed at {format_pt_time(created)} PT; still unfilled at {format_pt_time(now)} PT"
            set_order_status(conn, order["id"], "expired", STALE_REASON, now, lines=[STALE_REASON, detail])

