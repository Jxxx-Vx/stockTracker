"""One simulation cycle for both accounts (addendum A11), in a fixed order, on the latest snapshot.

The simulation never backfills: a cycle looks only at each symbol's latest fresh bar, so whatever happened while
the PC was off or asleep is never traded. The one exception is a day position whose end-of-day exit was missed,
which is closed at that session's last regular close, because a day trade is never held overnight.
"""

import argparse
import logging
import math
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from sqlite3 import Connection, Row

import pandas as pd

from tracker import accounts, invalidation, orders, rules_account
from tracker.accounts import (
    Bar,
    close_position,
    connect,
    ensure_started,
    get_note,
    live_orders,
    open_positions,
    process_fills,
    record_equity,
    set_note,
    set_order_status,
)
from tracker.config import (
    ACCOUNT_START_CASH,
    BAR_FRESH_MINUTES,
    DIP_TIME_STOP_DAYS,
    DISCOUNT_TIME_STOP_DAYS,
    MARKET_BENCHMARK,
    RULES_DAY_ORDERS_FROM_ET,
    RULES_DAY_ORDERS_STOP_BEFORE_CLOSE_MINUTES,
    RULES_DAY_ORDERS_UNTIL_ET,
    paths,
)
from tracker.market import (
    ET,
    REGULAR_OPEN,
    format_pt_time,
    is_regular_time,
    is_trading_day,
    last_regular_bar_start,
    next_trading_day,
    nth_trading_day_after,
    regular_close,
)
from tracker.plans import money, regular_bars
from tracker.snapshot import Loaded, load_snapshot

log = logging.getLogger(__name__)

TREND_DONE_NOTE = "trend_done"  # the ET date whose first regular cycle placed the trend orders
CLOSE_DONE_NOTE = "close_done"  # the ET date whose after-the-close step has run
EXPIRED_AT_CLOSE = "expired at the close"
SESSION_MISSED = "the next session was missed"
NO_DAY_ENTRIES_ON_LAST_BAR = "no new day entries on the session's last bar"
OHLC = ["open", "high", "low", "close"]


@dataclass
class MarketView:
    bars: dict[str, Bar]  # each symbol's latest regular-session bar, when fills are allowed now; else empty
    prices: dict[str, float]  # each symbol's latest price, any session
    close_on: Callable[[str, date], float | None]  # a symbol's last regular-session close on a date


# --- The market view ----------------------------------------------------------------


def _usable(value) -> float | None:
    """A price that may be traded at: a finite number above 0, as a float; else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _priced(column: pd.Series) -> pd.Series:
    """Which rows of a price column hold a finite price above 0."""
    return (column > 0) & (column < math.inf)


def market_view(loaded: Loaded, now: datetime) -> MarketView:
    """What a cycle at `now` may see of the snapshot's 5-minute bars, never a bar from after `now`.

    `bars` is filled only during the regular session: each symbol's latest regular-session bar of today, left
    out when it started more than BAR_FRESH_MINUTES before `now`.
    """
    intraday = loaded.intraday[loaded.intraday["ts"] <= now].sort_values("ts", kind="stable")
    latest = intraday[_priced(intraday["close"])].groupby("symbol")["close"].last()
    prices = {symbol: float(close) for symbol, close in latest.items()}
    bars = {}
    if is_regular_time(now):
        today = now.astimezone(ET).date()
        stamps = intraday["ts"].dt.tz_convert(ET)
        fresh = (
            (stamps.dt.date == today)
            & (stamps.dt.time >= REGULAR_OPEN)
            & (stamps.dt.time < regular_close(today))
            & (intraday["ts"] >= now - timedelta(minutes=BAR_FRESH_MINUTES))
        )
        for column in OHLC:
            fresh &= _priced(intraday[column])
        for row in intraday[fresh].groupby("symbol").tail(1).itertuples(index=False):
            bars[row.symbol] = Bar(row.ts.to_pydatetime(), *(float(getattr(row, column)) for column in OHLC))
    return MarketView(bars, prices, _close_on(loaded))


def _close_on(loaded: Loaded) -> Callable[[str, date], float | None]:
    def close_on(symbol: str, day: date) -> float | None:
        """The close of `symbol`'s last regular-session bar on `day`, or None when it has none."""
        closes = regular_bars(loaded.intraday_for(symbol).sort_index(), day)["close"]
        closes = closes[_priced(closes)]
        return float(closes.iloc[-1]) if len(closes) else None

    return close_on


# --- The cycle ----------------------------------------------------------------------


def run(conn: Connection, now: datetime, meta: dict, market: MarketView) -> None:
    """One cycle for both accounts, in this order:

    - start the accounts on a trading day, and do nothing until they exist
    - apply the Claude account's orders a research run handed over (data/orders.pending.json), if any
    - close day positions whose end-of-day exit was missed ("end of day (late)")
    - expire live orders left over from an earlier session
    - with fresh regular-session bars: the Rules trend orders and trend shorts (the day's first such cycle only),
      the review of
      the Rules account's unfilled buys (setups that broke are cancelled, stale ones expire; after the last-bar
      expiry of day buys below), the fill pass,
      the Rules day, dip, discount and day-short orders from 7:00 AM to 12:00 PM PT (an hour before an early
      close), and the dip
      positions' time stop; on the day's last regular bar, day buys expire before the fill pass and the end-of-day
      exit runs after it
    - once after the close on a trading day: expire today's orders, judge close-above triggers, trail the stops
    - an equity point whenever the fill pass or the after-the-close step ran
    - then the Traders personas, each in its own account (tracker.traders); a failure there is logged and never
      touches the two accounts
    """
    if not ensure_started(conn, now):
        return
    try:
        orders.apply_pending(conn, paths().data, now, market.prices)
    except Exception:
        log.exception("Claude's orders could not be handed over this cycle")
    et = now.astimezone(ET)
    today, clock = et.date(), et.time()
    _close_missed_day_exits(conn, now, market)
    _expire_earlier_orders(conn, now, today)

    fills_ran = bool(market.bars)
    if fills_ran:
        if get_note(conn, TREND_DONE_NOTE) != today.isoformat():
            rules_account.place_trend_orders(conn, now, meta, market.prices)
            rules_account.place_short_orders(conn, now, meta, market.prices)
            set_note(conn, TREND_DONE_NOTE, today.isoformat())
        if clock >= last_regular_bar_start(today):
            _expire_day_buys(conn, now)
        try:
            invalidation.review_orders(conn, now, meta, market.bars)
        except Exception:
            log.exception("the Rules account's unfilled orders could not be reviewed this cycle")
        process_fills(conn, now, market.bars, market.prices)
        if RULES_DAY_ORDERS_FROM_ET <= clock < _day_orders_until(today):
            rules_account.place_day_orders(conn, now, meta, market.prices)
            rules_account.place_dip_orders(conn, now, meta, market.prices)
            rules_account.place_discount_orders(conn, now, meta, market.prices)
            rules_account.place_day_short_orders(conn, now, meta, market.prices)
        if clock >= last_regular_bar_start(today):
            _day_exits(conn, now, market.bars)
        _time_stops(conn, now, market.bars, today, clock)

    settled = _after_the_close(conn, now, today, clock, meta, market)
    if fills_ran or settled:
        record_equity(conn, now, market.prices)
    _run_traders(conn, now, meta, market)


def _run_traders(conn: Connection, now: datetime, meta: dict, market: "MarketView") -> None:
    """The personas' turn, after the two accounts; nothing it raises reaches the cycle."""
    from tracker import traders  # imported here: traders builds on this module

    try:
        traders.run(conn, now, meta, market)
    except Exception:
        log.exception("the Traders personas could not run this cycle")


def _day_orders_until(day: date) -> time:
    """When the Rules account stops placing day orders: 12:00 PM PT, or an hour before an early close."""
    cutoff = timedelta(minutes=RULES_DAY_ORDERS_STOP_BEFORE_CLOSE_MINUTES)
    return min(RULES_DAY_ORDERS_UNTIL_ET, (datetime.combine(day, regular_close(day)) - cutoff).time())


def run_from_snapshot(conn: Connection, now: datetime, loaded: Loaded) -> None:
    """One cycle on a loaded snapshot."""
    run(conn, now, loaded.meta, market_view(loaded, now))


def _sold(price: float, side: str = "long") -> tuple[float, str]:
    """Closing at `price` after slippage against us, rounded to cents, with its slippage line: a long's sale lower,
    a short's buy to cover higher."""
    return accounts.exit_slipped(price, side)


Scope = str | Iterable[str] | None  # one account, a list of them, or None: the two accounts


def _close_missed_day_exits(conn: Connection, now: datetime, market: MarketView, scope: Scope = None) -> None:
    """Close each day position the end-of-day exit missed, at its session's last regular close.

    That is one entered before today, or today once the session has closed. The latest price stands in for an
    unknown close; a position with no usable price at all waits for the next cycle.
    """
    et = now.astimezone(ET)
    today, after_close = et.date(), et.time() >= regular_close(et.date())
    for position in open_positions(conn, scope):
        if position["style"] != "day":
            continue
        symbol = position["symbol"]
        entered = datetime.fromisoformat(position["entry_at"]).astimezone(ET).date()
        if not (entered < today or (entered == today and after_close)):
            continue
        exit_bar = datetime.combine(entered, last_regular_bar_start(entered), tzinfo=ET)
        missed = f"the {format_pt_time(exit_bar)} PT exit was missed"
        if (price := _usable(market.close_on(symbol, entered))) is not None:
            line = f"{missed}; closed at that session's last regular close {money(price)}"
        elif (price := _usable(market.prices.get(symbol))) is not None:
            line = (
                f"{missed}, and that session's last regular close is unknown; closed at the latest price {money(price)}"
            )
        else:
            log.warning("%s: day position %s missed its exit and has no usable price yet", symbol, position["id"])
            continue
        fill, slippage = _sold(price, accounts.side_of(position))
        close_position(conn, position["id"], fill, "end of day (late)", [line, slippage], now)


def _expire_earlier_orders(conn: Connection, now: datetime, today: date, scope: Scope = None) -> None:
    """Expire live orders from an earlier session: today-only orders, and armed orders whose session passed."""
    for order in live_orders(conn, scope):
        if order["session_date"] is None or date.fromisoformat(order["session_date"]) >= today:
            continue
        if order["status"] == "armed":
            set_order_status(conn, order["id"], "expired", SESSION_MISSED, now)
        elif order["expires"] == "today":
            set_order_status(conn, order["id"], "expired", EXPIRED_AT_CLOSE, now)


def _expire_day_buys(conn: Connection, now: datetime, scope: Scope = None) -> None:
    """Expire every live day buy, in both accounts, before the fill pass on the session's last regular bar:
    a day position opened there would be sold on the same bar."""
    for order in live_orders(conn, scope):
        if order["side"] in accounts.ENTRY_SIDES and order["style"] == "day":
            set_order_status(conn, order["id"], "expired", NO_DAY_ENTRIES_ON_LAST_BAR, now)


def _day_exits(conn: Connection, now: datetime, bars: dict[str, Bar], scope: Scope = None) -> None:
    """Sell every open day position (buy every day short back), in both accounts, at its bar's close: the day's
    last regular bar.

    One with no usable bar now is left for the late exit after the close.
    """
    for position in open_positions(conn, scope):
        if position["style"] != "day":
            continue
        bar = bars.get(position["symbol"])
        close = None if bar is None else _usable(bar.close)
        if close is None:
            log.warning("%s: no usable bar for the end-of-day exit; left for the late exit", position["symbol"])
            continue
        fill, slippage = _sold(close, accounts.side_of(position))
        done = "bought to cover" if accounts.is_short(position) else "sold"
        line = f"end of day: {done} on the {format_pt_time(bar.ts)} PT bar, close {money(close)}"
        close_position(conn, position["id"], fill, "end of day", [line, slippage], now)


def _ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th, …, 10th, 11th, 21st."""
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


HOLD_DAYS = {"dip": DIP_TIME_STOP_DAYS, "discount": DISCOUNT_TIME_STOP_DAYS}  # the plans' time stops, by style


def _dip_hold_days(position: Row) -> int | None:
    """The two accounts' time stop: DIP_TIME_STOP_DAYS for a dip position, DISCOUNT_TIME_STOP_DAYS for a discount
    tranche (from its own entry), none for the others."""
    return HOLD_DAYS.get(position["style"])


def _time_stops(
    conn: Connection, now: datetime, bars: dict[str, Bar], today: date, clock: time, scope: Scope = None,
    hold_days: Callable[[Row], int | None] = _dip_hold_days,
) -> None:
    """Sell every open position with a time stop (`hold_days`; for the two accounts, the dip positions after
    DIP_TIME_STOP_DAYS trading days, A21) at its bar's close: on the last regular bar of the due day, or, when no
    cycle reached that bar, at the next fresh bar.

    It runs after the fill pass, so a stop or target hit on the same bar wins. One with no usable bar now waits.
    """
    for position in open_positions(conn, scope):
        days = hold_days(position)
        if days is None:
            continue
        entered = datetime.fromisoformat(position["entry_at"]).astimezone(ET).date()
        due = nth_trading_day_after(entered, days)
        if not (today > due or (today == due and clock >= last_regular_bar_start(today))):
            continue
        bar = bars.get(position["symbol"])
        close = None if bar is None else _usable(bar.close)
        if close is None:
            log.warning("%s: no usable bar for the position's time stop; it waits", position["symbol"])
            continue
        fill, slippage = _sold(close, accounts.side_of(position))
        line = (
            f"time stop: {days} trading days since the entry on {entered.isoformat()}; "
            f"sold on the {format_pt_time(bar.ts)} PT bar, close {money(close)}"
        )
        if today > due:
            line += f" (late: the {_ordinal(days)} trading day was {due.isoformat()})"
        close_position(conn, position["id"], fill, "time stop", [line, slippage], now)


def _after_the_close(
    conn: Connection, now: datetime, today: date, clock: time, meta: dict, market: MarketView
) -> bool:
    """Once per trading day after the regular close: settle today's orders, then trail the Rules stops.

    Today-only orders expire, except close-above triggers, which are judged on the close: met, the order is armed
    to buy at the next session's first regular bar; not met, it expires. An armed order whose session this was
    never got a regular cycle, so it expires. True when this step ran.
    """
    if not is_trading_day(today) or clock < regular_close(today):
        return False
    if get_note(conn, CLOSE_DONE_NOTE) == today.isoformat():
        return False
    _settle_orders(conn, now, today, market)
    rules_account.trail_stops(conn, now, meta, today, market.close_on)
    set_note(conn, CLOSE_DONE_NOTE, today.isoformat())
    return True


def _settle_orders(conn: Connection, now: datetime, today: date, market: MarketView, scope: Scope = None) -> None:
    """After the close: today's today-only orders expire, armed ones too, and close-above triggers are judged."""
    for order in live_orders(conn, scope):
        if order["expires"] != "today" or order["session_date"] != today.isoformat():
            continue
        if order["status"] == "armed":
            set_order_status(conn, order["id"], "expired", SESSION_MISSED, now)
        elif order["type"] == "close_above":
            _judge_close_above(conn, order, now, today, market.close_on(order["symbol"], today))
        else:
            set_order_status(conn, order["id"], "expired", EXPIRED_AT_CLOSE, now)


def _judge_close_above(conn: Connection, order: Row, now: datetime, today: date, close: float | None) -> None:
    """Arm a close-above order for the next session when today's close beat its trigger; else expire it."""
    trigger, close = order["price"], _usable(close)
    if close is not None and close > trigger:
        why = (
            f"closed at {money(close)} above the trigger {money(trigger)}; "
            "buys at the next session's first regular bar"
        )
        set_order_status(conn, order["id"], "armed", why, now, step=2, session_date=next_trading_day(today))
        return
    if close is None:
        why = f"no regular-session close to judge the trigger {money(trigger)} against"
    else:
        why = f"did not close above {money(trigger)}"
    set_order_status(conn, order["id"], "expired", why, now)


# --- Starting at a past session's close ---------------------------------------------


def start_at_close(conn: Connection, day: date, loaded: Loaded, now: datetime) -> tuple[datetime, float]:
    """Start both accounts at `day`'s regular close, with QQQ's close that day from the snapshot as the benchmark's
    baseline, and mark that day's after-the-close step done so the loop leaves the session alone. Returns the start
    time and QQQ's close.

    Raises ValueError, and changes nothing, before that close, when the snapshot has no QQQ close that day, or
    whenever accounts.start_at_close refuses.
    """
    close_at = datetime.combine(day, regular_close(day), tzinfo=ET)
    if now < close_at:
        raise ValueError(f"{day}'s close has not happened yet")
    qqq = _close_on(loaded)(MARKET_BENCHMARK, day)
    if qqq is None:
        raise ValueError(f"the snapshot has no regular-session {MARKET_BENCHMARK} close on {day}")
    at = accounts.start_at_close(conn, day, qqq)
    set_note(conn, CLOSE_DONE_NOTE, day.isoformat())
    return at, qqq


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    """`python -m tracker.simulate --start YYYY-MM-DD`: start the accounts at that session's close. Run it with the
    server stopped, before the loop has started the accounts on its own."""
    parser = argparse.ArgumentParser(prog="python -m tracker.simulate")
    parser.add_argument("--start", required=True, type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="the trading day whose regular close the accounts start at")
    args = parser.parse_args(argv)
    now = now or datetime.now(ET)
    loaded = load_snapshot(paths().data)
    if loaded is None:
        print("Not started: there is no saved snapshot; run python -m tracker.fetch first.")
        return 1
    conn = connect()
    try:
        at, qqq = start_at_close(conn, args.start, loaded, now)
    except ValueError as exc:
        print(f"Not started: {exc}.")
        return 1
    finally:
        conn.close()
    clock = at.strftime("%I:%M %p").lstrip("0")
    print(f"Started both accounts with {money(ACCOUNT_START_CASH)} at {at:%a %Y-%m-%d} {clock} ET; "
          f"{MARKET_BENCHMARK} baseline {money(qqq)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
