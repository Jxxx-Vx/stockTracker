"""The simulation cycle (A11): the Rules account's orders, Claude's hand-over, day exits, close-above triggers,
trailing stops and the order a cycle runs in."""

import json
from dataclasses import asdict, replace
from datetime import date, datetime

import pandas as pd
import pytest

from tests.fakes import FAKE_NOW, make_home_snapshot
from tracker.accounts import (
    Bar,
    close_position,
    connect,
    ensure_started,
    get_note,
    open_positions,
    place_order,
    process_fills,
    set_order_status,
    started_on,
)
from tracker.accounts import account_view, equity_series
from tracker.accounts import start_at_close as accounts_start_at_close
from tracker.config import paths
from tracker.dips import DIP_TAG, dip_result
from tracker.market import ET, PT
from tracker.orders import PENDING_FILE, write_pending
from tracker.plans import Plan, dip_plan, discount_plan, trend_plan
from tracker.rules_account import cooling_off, trail_stops
from tracker.simulate import MarketView, market_view, run, start_at_close
from tracker.simulate import main as simulate_main
from tracker.snapshot import Loaded, load_snapshot

TODAY = date(2026, 11, 19)  # a Thursday


@pytest.fixture
def conn(tmp_path, home):
    """The accounts in a throwaway home, so a cycle never reads the real project's data folder."""
    connection = connect(tmp_path / "accounts.db")
    yield connection
    connection.close()


# --- Helpers --------------------------------------------------------------------


def pt(h, m, day=19):
    """An aware time in PT on 2026-11-`day`."""
    return datetime(2026, 11, day, h, m, tzinfo=PT)


def et(h, m, day=19):
    return datetime(2026, 11, day, h, m, tzinfo=ET)


def bar(ts, o, h, low, c):
    return Bar(ts, o, h, low, c)


def flat(ts, price):
    """A bar that never leaves one price."""
    return Bar(ts, price, price, price, price)


def view(bars, prices=None, closes=None):
    """A MarketView by hand; `closes` maps (symbol, date) to that session's last regular close."""
    closes = closes or {}
    return MarketView(
        bars=dict(bars),
        prices=dict(prices) if prices is not None else {symbol: b.close for symbol, b in bars.items()},
        close_on=lambda symbol, day: closes.get((symbol, day)),
    )


def day_plan(symbol, *, kind="up", entry=100.0, stop=99.0, target=102.0, **inputs):
    """An "ok" day plan as the snapshot stores it, with the stale flag beside it."""
    plan = Plan(
        symbol,
        "day",
        kind,
        "ok",
        order="limit" if kind == "up" else "trigger",
        entry=entry,
        stop=stop,
        target=target,
        risk_pct=(entry - stop) / entry,
        reward_risk=(target - entry) / (entry - stop),
        headline=f"Pullback buy at ${entry:,.2f}",
        rule=f"{symbol}: the day plan's rule",
        inputs={
            "vwap": entry,
            "slope": 0.006,
            "window_low": entry - 0.5,
            "window_high": entry + 1.0,
            "window_bars": 24,
            "session": TODAY.isoformat(),
        }
        | inputs,
    )
    return asdict(plan) | {"stale": False}


def meta(*, mood="Risk-on", trend=(), trend_picks=(), on_deck=(), trend_plans=None, day=None, day_picks=(),
         day_plans=None, dip=(), dip_picks=(), dip_plans=None):
    """A snapshot's meta with only what the simulation reads; each day plan gets an in-play day row."""
    day_plans = day_plans or {}
    if day is None:
        day = [
            {"symbol": s, "status": "ranked", "price": p["entry"] + 0.2, "atr": 2.0, "score": 70.0, "passes_gate": True}
            for s, p in day_plans.items()
        ]
    return {
        "mood": {"mood": mood, "line": f"Market: {mood} · S&P below 50-day, above 200-day · Nasdaq below 50-day"},
        "trend": list(trend),
        "trend_picks": list(trend_picks),
        "on_deck": list(on_deck),
        "trend_plans": trend_plans or {},
        "day": day,
        "day_picks": list(day_picks),
        "day_plans": day_plans,
        "dip": list(dip),
        "dip_picks": list(dip_picks),
        "dip_plans": dip_plans or {},
    }


def day_meta(picks, plans, mood="Risk-on"):
    return meta(mood=mood, day_picks=picks, day_plans=plans)


DIPX = dict(  # Task 19's worked example: dip score 54
    price=99.0, ma50=106.0, ma200=110.0, ma200_prev=108.0, atr=4.0, rsi=25.0, sentiment=60.0, news_word="positive",
    last_close=98.5, prior_close=97.0,
)
# a trigger at $100.10 (today's high $100.00 × 1.001), stop $95.10, target the 20-day $110.10
DIP_PLAN = asdict(dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=110.1)) | {"stale": False}
DIP_ROW = asdict(dip_result("DIPX", **DIPX)) | {"tag": DIP_TAG}


def dip_meta(picks, plans, mood="Risk-on"):
    return meta(mood=mood, dip_picks=picks, dip_plans=plans, dip=[DIP_ROW])


def dec(d, h, m):
    """An aware time in ET on 2026-12-`d`."""
    return datetime(2026, 12, d, h, m, tzinfo=ET)


TREND_SETUPS = {"AAA": "Uptrend", "BBB": "Uptrend", "CCC": "Near the 200-day", "DDD": "Near the 200-day"}
TREND_PLANS = {
    # price within 3% of the 50-day: buy now, up to $101.97, stop $98
    "AAA": asdict(trend_plan("AAA", "Uptrend", price=100.0, ma50=99.0, ma200=80.0, atr=2.0, low_20d=95.0)),
    # more than 3% above the 50-day: a limit at the 50-day $100, stop $98
    "BBB": asdict(trend_plan("BBB", "Uptrend", price=110.0, ma50=100.0, ma200=80.0, atr=2.0, low_20d=105.0)),
    # on deck: buy on a close above $101 (1.01 × the 200-day), stop $97, risk 4.0%
    "CCC": asdict(trend_plan("CCC", "Near the 200-day", price=99.0, ma50=95.0, ma200=100.0, atr=2.0, low_20d=97.0)),
    # on deck, but the 20-day low makes the risk 20.8%: wait
    "DDD": asdict(trend_plan("DDD", "Near the 200-day", price=99.0, ma50=95.0, ma200=100.0, atr=2.0, low_20d=80.0)),
}


def trend_meta(*, trend_picks=("AAA", "BBB"), on_deck=("CCC", "DDD"), **more):
    rows = [
        {"symbol": s, "status": "ranked", "setup": setup, "total": 81.3, "ma50": TREND_PLANS[s]["inputs"]["ma50"],
         "atr": 2.0}
        for s, setup in TREND_SETUPS.items()
    ]
    return meta(trend=rows, trend_picks=trend_picks, on_deck=on_deck, trend_plans=TREND_PLANS, **more)


def _orders(conn, symbol=None):
    sql, params = "SELECT * FROM orders", ()
    if symbol is not None:
        sql, params = sql + " WHERE symbol = ?", (symbol,)
    return conn.execute(sql + " ORDER BY id", params).fetchall()


def _order(conn, order_id):
    return conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


def _position(conn, position_id):
    return conn.execute("SELECT * FROM positions WHERE id = ?", (position_id,)).fetchone()


def _positions(conn, symbol):
    return conn.execute("SELECT * FROM positions WHERE symbol = ? ORDER BY id", (symbol,)).fetchall()


def _lines(row, step):
    """Every line a row's decision log holds under one step, in order."""
    return [line for entry in json.loads(row["log"]) if entry["step"] == step for line in entry["lines"]]


def _insert_position(conn, account, symbol, style, *, stop, at, entry=100.0, target=None):
    """An open position written straight to the table (the accounts are started first)."""
    ensure_started(conn, at)
    stamp = at.astimezone(ET).isoformat()
    cursor = conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, entry_bar_ts, stop, "
        "initial_stop, target, status) VALUES (?, ?, ?, 10, ?, ?, ?, ?, ?, ?, 'open')",
        (account, symbol, style, entry, stamp, stamp, stop, stop, target),
    )
    conn.commit()
    return cursor.lastrowid


def _arm_ccc(conn, day):
    """CCC's close-above order, placed at `day`'s first regular cycle and armed by its close of $102."""
    deck = trend_meta(trend_picks=(), on_deck=("CCC",))
    run(conn, pt(6, 35, day), deck, view({"CCC": flat(pt(6, 35, day), 99.0)}))
    run(conn, pt(13, 5, day), deck, view({}, closes={("CCC", date(2026, 11, day)): 102.0}))
    [order] = _orders(conn, "CCC")
    assert order["status"] == "armed"
    return order


def _equity_rows(conn):
    rows = conn.execute("SELECT account, COUNT(*) AS n FROM equity GROUP BY account").fetchall()
    return {row["account"]: row["n"] for row in rows}


def _loaded(rows):
    """A snapshot by hand from (symbol, ts, open, high, low, close) rows."""
    intraday = pd.DataFrame(rows, columns=["symbol", "ts", "open", "high", "low", "close"]).assign(volume=1000.0)
    intraday["ts"] = pd.to_datetime(intraday["ts"], utc=True).dt.tz_convert(ET)
    return Loaded({}, pd.DataFrame(), intraday)


# --- Day orders -------------------------------------------------------------------


def test_rules_places_day_orders_only_between_7_and_12_pt(conn):
    plans = {"AAPL": day_plan("AAPL")}
    run(conn, pt(6, 55), day_meta(["AAPL"], plans), view({"AAPL": flat(pt(6, 55), 101.0)}))
    assert _orders(conn) == []

    run(conn, pt(7, 0), day_meta(["AAPL"], plans), view({"AAPL": flat(pt(7, 0), 101.0)}))
    [order] = _orders(conn)
    assert (order["account"], order["symbol"], order["style"], order["status"]) == ("rules", "AAPL", "day", "open")
    assert (order["type"], order["expires"], order["session_date"]) == ("limit", "today", "2026-11-19")

    plans["MSFT"] = day_plan("MSFT")
    run(conn, pt(12, 0), day_meta(["AAPL", "MSFT"], plans), view({"AAPL": flat(pt(12, 0), 101.0)}))
    assert [o["symbol"] for o in _orders(conn)] == ["AAPL"]


def test_day_order_keeps_its_levels_and_is_one_per_ticker_per_session(conn):
    first = day_meta(["AAPL"], {"AAPL": day_plan("AAPL", entry=100.0, stop=99.0, target=102.0)})
    run(conn, pt(7, 0), first, view({"AAPL": bar(pt(7, 0), 101.0, 101.5, 100.8, 101.2)}))

    moved = day_meta([], {"AAPL": day_plan("AAPL", entry=105.0, stop=104.0, target=107.0)})
    run(conn, pt(7, 5), moved, view({"AAPL": bar(pt(7, 5), 101.0, 101.5, 100.8, 101.2)}))
    [order] = _orders(conn, "AAPL")
    assert (order["price"], order["stop"], order["target"], order["status"]) == (100.0, 99.0, 102.0, "open")

    run(conn, pt(7, 10), first, view({"AAPL": bar(pt(7, 10), 100.6, 100.7, 99.8, 100.3)}))  # the limit fills
    run(conn, pt(7, 15), first, view({"AAPL": bar(pt(7, 15), 101.0, 102.5, 100.9, 102.2)}))  # the target sells
    [position] = _positions(conn, "AAPL")
    assert position["status"] == "closed" and position["exit_reason"] == "target"

    run(conn, pt(7, 20), first, view({"AAPL": flat(pt(7, 20), 101.0)}))
    [order] = _orders(conn, "AAPL")
    assert order["status"] == "filled"


def test_rules_day_entry_log_names_the_plan_and_the_checks(conn):
    plan = day_plan("AAPL", entry=286.10, stop=285.40, target=287.99, vwap=286.10, window_low=285.50)
    plan["reward_risk"] = 2.7
    rows = dict(
        trend=[{"symbol": "AAPL", "status": "ranked", "setup": "Uptrend", "total": 81.312, "ma50": 280.0, "atr": 5.0}],
        day=[{"symbol": "AAPL", "status": "ranked", "price": 287.0, "atr": 3.0, "score": 76.0, "passes_gate": True}],
    )
    run(conn, pt(7, 0), meta(day_picks=["AAPL"], day_plans={"AAPL": plan}, **rows), view({"AAPL": flat(pt(7, 0), 287)}))
    [order] = _orders(conn)
    assert _lines(order, 1) == [
        "Day-trade plan, Up case: last 2 h slope +0.6%/h, price above VWAP $286.10",
        "Setup: Uptrend · trend score 81 · in-play score 76 · Market: Risk-on",
        "In-play gate ✓ · plan valid ✓ · reward:risk 2.7 ✓ · buy level within 0.5 × ATR of the price ✓",
        "Risk-on market: risk 1.0× · volatility unknown: risk 1.0× → 15% risk per trade",
    ]
    assert json.loads(order["where_lines"]) == ["limit = the higher of VWAP $286.10 and the 2-hour low $285.50"]
    assert order["reason"] == "AAPL: the day plan's rule"


def test_day_entry_log_for_a_sideways_plan_on_a_short_window_without_a_trend_rank(conn):
    plan = day_plan("LEVX", kind="sideways", entry=51.05, stop=49.50, target=54.00, vwap=50.0, slope=-0.001,
                    window_high=51.0, window_bars=6)
    day = [{"symbol": "LEVX", "status": "ranked", "price": 50.6, "atr": 2.0, "score": 70.0, "passes_gate": True}]
    run(conn, pt(7, 0), meta(mood="Mixed", day=day, day_picks=["LEVX"], day_plans={"LEVX": plan}),
        view({"LEVX": flat(pt(7, 0), 50.6)}))
    [order] = _orders(conn)
    assert _lines(order, 1)[:2] == [
        "Day-trade plan, Sideways case: last 30 min slope −0.1%/h, price above VWAP $50.00",
        "In-play score 70 · Market: Mixed",
    ]
    assert json.loads(order["where_lines"]) == ["trigger = 30-minute high $51.00 × 1.001"]


def test_stale_or_unusable_day_plans_are_never_traded(conn):
    stale = day_plan("AAPL") | {"stale": True}
    skip = day_plan("MSFT") | {"status": "skip"}
    run(conn, pt(7, 0), day_meta(["AAPL", "MSFT"], {"AAPL": stale, "MSFT": skip}), view({"AAPL": flat(pt(7, 0), 101)}))
    assert _orders(conn) == []


def test_a_malformed_plan_never_blocks_the_cycle(conn):
    position_id = _insert_position(conn, "rules", "STOPME", "trend", stop=95.0, at=pt(6, 35))
    broken_day = day_plan("BAD") | {"field_from_another_version": 1}
    broken_trend = dict(TREND_PLANS["BBB"], symbol="BADT", inputs={})  # a buy-zone plan missing its 50-day
    plans = {"BAD": broken_day, "AAPL": day_plan("AAPL")}
    broken = trend_meta(trend_picks=("BADT", "BBB"), on_deck=(), day_picks=["BAD", "AAPL"], day_plans=plans)
    broken["trend_plans"] = dict(TREND_PLANS, BADT=broken_trend)
    bars = {"STOPME": bar(pt(7, 0), 96.0, 96.0, 94.0, 94.5), "BBB": flat(pt(7, 0), 109.0)}
    run(conn, pt(7, 0), broken, view(bars))
    assert _position(conn, position_id)["exit_reason"] == "trend stop"
    assert [o["symbol"] for o in _orders(conn)] == ["BBB", "AAPL"]


def test_day_positions_are_sold_on_the_1255_bar(conn):
    rules = _insert_position(conn, "rules", "AAPL", "day", stop=90.0, target=120.0, at=pt(9, 0))
    claude = _insert_position(conn, "claude", "MSFT", "day", stop=90.0, target=120.0, at=pt(9, 0))
    bars = {"AAPL": bar(et(15, 55), 101.0, 101.5, 100.5, 101.3), "MSFT": bar(et(15, 55), 99.9, 100.2, 99.5, 99.7)}
    run(conn, pt(12, 56), meta(), view(bars))
    for position_id, close in ((rules, 101.3), (claude, 99.7)):
        position = _position(conn, position_id)
        assert (position["status"], position["exit_reason"]) == ("closed", "end of day")
        assert position["exit_price"] == round(close * 0.9995, 2)
    assert _lines(_position(conn, rules), 5)[0] == "end of day: sold on the 12:55 PM PT bar, close $101.30"


def test_early_close_day_exits_on_the_last_regular_bar(conn):
    position_id = _insert_position(conn, "rules", "AAPL", "day", stop=90.0, at=pt(7, 30, 27))
    plans = {"MSFT": day_plan("MSFT")}
    bars = {"AAPL": bar(et(12, 55, 27), 101.0, 101.5, 100.5, 101.3), "MSFT": flat(et(12, 55, 27), 101.0)}
    run(conn, pt(9, 56, 27), day_meta(["MSFT"], plans), view(bars))  # Nov 27 closes at 1:00 PM ET
    position = _position(conn, position_id)
    assert (position["exit_reason"], position["exit_price"]) == ("end of day", round(101.3 * 0.9995, 2))
    assert _lines(position, 5)[0] == "end of day: sold on the 9:55 AM PT bar, close $101.30"
    assert _orders(conn, "MSFT") == []  # no new day order once the exit bar has come


def test_early_close_day_orders_stop_an_hour_before_the_close(conn):
    plans = {"AAPL": day_plan("AAPL"), "MSFT": day_plan("MSFT")}
    run(conn, pt(8, 55, 27), day_meta(["AAPL"], plans), view({"AAPL": flat(pt(8, 55, 27), 101.0)}))
    assert [o["symbol"] for o in _orders(conn)] == ["AAPL"]
    # Nov 27 closes at 1:00 PM ET (10:00 AM PT): no new day entries from 12:00 PM ET (9:00 AM PT)
    run(conn, pt(9, 5, 27), day_meta(["AAPL", "MSFT"], plans), view({"MSFT": flat(pt(9, 5, 27), 101.0)}))
    assert [o["symbol"] for o in _orders(conn)] == ["AAPL"]

def test_day_buys_expire_on_the_sessions_last_bar_instead_of_filling(conn):
    ensure_started(conn, pt(9, 0))
    ids = [
        place_order(
            conn, account, symbol=symbol, side="buy", style="day", type="limit", price=100.0, stop=99.0,
            target=102.0, expires="today", session_date=TODAY, reason="rule", source=account, why=[], where=[],
            now=pt(9, 0),
        )
        for account, symbol in (("rules", "AAPL"), ("claude", "MSFT"))
    ]
    trend_id = place_order(
        conn, "rules", symbol="QQQ", side="buy", style="trend", type="limit", price=100.0, stop=95.0, target=None,
        expires="gtc", session_date=TODAY, reason="rule", source="rules", why=[], where=[], now=pt(9, 0),
    )
    bars = {s: bar(et(15, 55), 100.5, 100.6, 99.8, 100.2) for s in ("AAPL", "MSFT", "QQQ")}  # the limits would fill
    run(conn, pt(12, 56), meta(), view(bars))
    reason = "no new day entries on the session's last bar"
    for order_id in ids:
        order = _order(conn, order_id)
        assert (order["status"], order["status_reason"]) == ("expired", reason)
        assert _lines(order, 6) == [reason]
    assert _positions(conn, "AAPL") == [] and _positions(conn, "MSFT") == []
    assert _order(conn, trend_id)["status"] == "filled"  # only day buys expire


@pytest.mark.parametrize("plan, step_4", [
    (  # the Down case: stop VWAP − 0.3 × ATR, target the session high, the nearest level above the entry
        day_plan("AAPL", kind="down", entry=100.0, stop=99.1, target=102.0, atr=3.0, prev_close=103.0,
                 day_high=102.0, avg_abs_change=0.2),
        ["initial stop $99.10 = VWAP $100.00 − 0.3 × ATR $3.00",
         "target $102.00 = the session high, the nearest level above the entry"],
    ),
    (  # the Up case with nothing above the entry: target 1.5 × the risk
        day_plan("AAPL", entry=100.0, stop=99.4, target=100.9, window_low=99.5, atr=3.0, prev_close=95.0,
                 day_high=99.9, avg_abs_change=0.4),
        ["initial stop $99.40 = the lower of VWAP $100.00 and the 2-hour low $99.50 − 0.25 × the average 5-minute "
         "move $0.40",
         "target $100.90 = the entry $100.00 + 1.5 × the risk $0.60"],
    ),
], ids=["down", "up"])
def test_rules_day_step_4_says_where_the_stop_and_target_came_from(conn, plan, step_4):
    plans = day_meta(["AAPL"], {"AAPL": plan})
    run(conn, pt(7, 0), plans, view({"AAPL": flat(pt(7, 0), 100.2)}))
    run(conn, pt(7, 5), plans, view({"AAPL": bar(pt(7, 5), 99.8, 100.5, 99.7, 100.2)}))
    [position] = _positions(conn, "AAPL")
    assert _lines(position, 4) == step_4


def test_day_orders_expire_at_the_close(conn):
    run(conn, pt(7, 0), day_meta(["AAPL"], {"AAPL": day_plan("AAPL")}), view({"AAPL": flat(pt(7, 0), 101.0)}))
    run(conn, pt(13, 5), day_meta([], {}), view({}))
    [order] = _orders(conn)
    assert (order["status"], order["status_reason"]) == ("expired", "expired at the close")
    assert _lines(order, 6) == ["expired at the close"]


def test_day_position_left_open_by_a_gap_is_closed_late(conn):
    position_id = _insert_position(conn, "rules", "AAPL", "day", stop=290.0, entry=295.0, at=pt(9, 0))
    stop_it = bar(et(9, 40, 20), 295.0, 296.0, 280.0, 285.0)  # would hit the stop if the fill pass came first
    run(conn, et(9, 40, 20), meta(), view({"AAPL": stop_it}, closes={("AAPL", TODAY): 300.00}))
    position = _position(conn, position_id)
    assert (position["exit_price"], position["exit_reason"]) == (299.85, "end of day (late)")
    assert _lines(position, 5)[:2] == [
        "the 12:55 PM PT exit was missed; closed at that session's last regular close $300.00",
        "slippage −0.05% = $0.15 → $299.85",
    ]


def test_day_position_entered_today_is_closed_late_after_the_close(conn):
    position_id = _insert_position(conn, "claude", "AAPL", "day", stop=90.0, at=pt(9, 0))
    run(conn, pt(13, 5), meta(), view({}, closes={("AAPL", TODAY): 110.0}))
    assert _position(conn, position_id)["exit_reason"] == "end of day (late)"


def test_late_exit_without_a_usable_price_is_skipped_not_raised(conn):
    position_id = _insert_position(conn, "rules", "AAPL", "day", stop=90.0, at=pt(9, 0))
    run(conn, pt(6, 0, 20), meta(), view({}, prices={"AAPL": float("nan")}))
    assert _position(conn, position_id)["status"] == "open"
    run(conn, pt(6, 5, 20), meta(), view({}, prices={"AAPL": 104.0}))  # no close for Nov 19: the latest price
    position = _position(conn, position_id)
    assert (position["exit_reason"], position["exit_price"]) == ("end of day (late)", round(104.0 * 0.9995, 2))
    assert _lines(position, 5)[0].endswith("closed at the latest price $104.00")


def test_no_backfill_after_a_gap(conn):
    ensure_started(conn, pt(7, 0, 18))
    stale_id = place_order(
        conn, "rules", symbol="MSFT", side="buy", style="day", type="limit", price=50.0, stop=45.0, target=60.0,
        expires="today", session_date=date(2026, 11, 18), reason="rule", source="rules", why=[], where=[],
        now=pt(7, 0, 18),
    )
    place_order(
        conn, "rules", symbol="AAPL", side="buy", style="trend", type="market", price=None, stop=95.0, target=None,
        expires="today", session_date=TODAY, reason="rule", source="rules", why=[], where=[], now=pt(9, 0),
    )
    process_fills(conn, pt(9, 0), {"AAPL": flat(pt(9, 0), 100.0)}, {"AAPL": 100.0})

    bars = {"AAPL": bar(pt(11, 0), 98.5, 99.0, 97.0, 98.0), "MSFT": bar(pt(11, 0), 45.0, 46.0, 40.0, 45.0)}
    run(conn, pt(11, 0), meta(), view(bars))  # no run from 9:00 to 11:00 PT
    [position] = open_positions(conn)
    assert (position["symbol"], position["stop"]) == ("AAPL", 95.0)
    stale = _order(conn, stale_id)
    assert (stale["status"], stale["status_reason"]) == ("expired", "expired at the close")
    assert _positions(conn, "MSFT") == []


# --- Dip orders and the time stop (A21) ---------------------------------------------


def test_rules_places_a_dip_order_in_the_window_even_when_risk_off(conn):
    risk_off = trend_meta(mood="Risk-off", dip_picks=["DIPX"], dip_plans={"DIPX": DIP_PLAN}, dip=[DIP_ROW])
    bars = {"AAA": flat(pt(6, 55), 100.2), "DIPX": flat(pt(6, 55), 99.0)}
    run(conn, pt(6, 55), risk_off, view(bars))
    assert _orders(conn) == []

    run(conn, pt(7, 0), risk_off, view({"DIPX": flat(pt(7, 0), 99.0)}))
    [order] = _orders(conn)  # and no trend order: Risk-off still blocks those
    assert (order["account"], order["status"], order["session_date"]) == ("rules", "open", "2026-11-19")
    assert (order["style"], order["type"], order["price"], order["stop"], order["target"], order["expires"]) == (
        "dip", "trigger", pytest.approx(100.1), pytest.approx(95.1), pytest.approx(110.1), "today",
    )
    assert order["risk_fraction"] == pytest.approx(0.03) and order["reason"] == DIP_PLAN["rule"]
    assert _lines(order, 1) == [
        "Dip-buy rule, against the trend: dip score 54 (oversold 20 + long-term 10 + news 9 + bounce 15)",
        "Sharp drop or oversold ✓ · long-term intact ✓ · news not negative ✓ · bounce ✓",
        "Market: Risk-off",
        "Half size: 7.5% risk per trade before the market's scaling; dip buys are allowed on Risk-off days",
        "Risk-off market: risk 0.4× · volatility unknown: risk 1.0× → 7.5% × 0.4 = 3% risk per trade",
    ]
    assert json.loads(order["where_lines"]) == ["trigger = today's high $100.00 × 1.001"]


def test_one_dip_order_per_ticker_per_session(conn):
    dips = dip_meta(["DIPX"], {"DIPX": DIP_PLAN})
    for minute in (0, 5):
        run(conn, pt(7, minute), dips, view({"DIPX": flat(pt(7, minute), 99.0)}))
    [order] = _orders(conn)
    set_order_status(conn, order["id"], "expired", "gone", pt(7, 7))
    run(conn, pt(7, 10), dips, view({"DIPX": flat(pt(7, 10), 99.0)}))
    assert len(_orders(conn)) == 1

    run(conn, pt(7, 0, 20), dips, view({"DIPX": flat(pt(7, 0, 20), 99.0)}))
    _, second = _orders(conn)
    assert (second["style"], second["status"], second["session_date"]) == ("dip", "open", "2026-11-20")


def test_no_dip_order_after_the_window_or_for_a_stale_or_skip_plan(conn):
    run(conn, pt(12, 0), dip_meta(["DIPX"], {"DIPX": DIP_PLAN}), view({"DIPX": flat(pt(12, 0), 99.0)}))
    assert _orders(conn) == []
    stale = dip_meta(["DIPX"], {"DIPX": DIP_PLAN | {"stale": True}})
    run(conn, pt(7, 0, 20), stale, view({"DIPX": flat(pt(7, 0, 20), 99.0)}))
    skip = dip_meta(["DIPX"], {"DIPX": DIP_PLAN | {"status": "skip"}})
    run(conn, pt(7, 5, 20), skip, view({"DIPX": flat(pt(7, 5, 20), 99.0)}))
    missing = dip_meta(["DIPX"], {})
    run(conn, pt(7, 10, 20), missing, view({"DIPX": flat(pt(7, 10, 20), 99.0)}))
    assert _orders(conn) == []

    dips = dip_meta(["DIPX"], {"DIPX": DIP_PLAN})
    held = _insert_position(conn, "rules", "DIPX", "trend", stop=90.0, at=pt(7, 0, 20))
    run(conn, pt(7, 15, 20), dips, view({"DIPX": flat(pt(7, 15, 20), 99.0)}))
    assert _orders(conn) == []
    close_position(conn, held, 99.0, "sell order", [], pt(7, 16, 20))
    live = place_order(
        conn, "rules", symbol="DIPX", side="buy", style="trend", type="limit", price=90.0, stop=85.0, target=None,
        expires="gtc", session_date=date(2026, 11, 20), reason="rule", source="rules", why=[], where=[],
        now=pt(7, 16, 20),
    )
    run(conn, pt(7, 20, 20), dips, view({"DIPX": flat(pt(7, 20, 20), 99.0)}))
    assert [o["id"] for o in _orders(conn)] == [live]


def _enter_dipx(conn):
    """The Rules account's dip buy of DIPX: ordered by the 7:00 AM PT cycle, filled on the 7:05 one."""
    dips = dip_meta(["DIPX"], {"DIPX": DIP_PLAN})
    run(conn, pt(7, 0), dips, view({"DIPX": flat(pt(7, 0), 99.0)}))
    run(conn, pt(7, 5), dips, view({"DIPX": bar(et(10, 5), 100.0, 100.5, 99.9, 100.3)}))
    [position] = open_positions(conn)
    return position


def test_dip_fill_is_half_size_and_logged(conn):
    position = _enter_dipx(conn)
    assert (position["symbol"], position["style"], position["shares"]) == ("DIPX", "dip", 996)
    assert (position["entry_price"], position["target"]) == (100.35, pytest.approx(110.1))
    cash = conn.execute("SELECT cash FROM accounts WHERE name = 'rules'").fetchone()["cash"]
    assert cash == pytest.approx(51.40)
    assert "trigger = today's high $100.00 × 1.001" in _lines(position, 2)
    sizing = _lines(position, 3)
    assert "risk budget: 7.5% = $7,500.00" in sizing
    assert "risk per share = entry − stop = $100.35 − $95.10 = $5.25 → the risk limit allows 1,428 shares" in sizing
    assert "chosen: 996 shares, limited by available cash" in sizing
    assert len(_orders(conn)) == 1


def test_dip_step_4_says_where_the_stop_and_target_came_from(conn):
    position = _enter_dipx(conn)
    assert _lines(position, 4) == [
        "initial stop $95.10 = the 10-day low $97.10 − 0.5 × ATR $4.00",
        "target $110.10 = the 20-day average",
    ]


def test_dip_position_is_not_sold_at_the_day_exit(conn):
    position = _enter_dipx(conn)
    run(conn, pt(12, 56), dip_meta([], {}), view({"DIPX": flat(et(15, 55), 101.0)}))
    run(conn, pt(13, 5), dip_meta([], {}), view({}, closes={("DIPX", TODAY): 101.0}))
    assert _position(conn, position["id"])["status"] == "open"


def test_time_stop_sells_at_the_close_of_the_tenth_trading_day(conn):
    position = _enter_dipx(conn)
    quiet = dip_meta([], {})
    run(conn, dec(3, 15, 56), quiet, view({"DIPX": flat(dec(3, 15, 55), 104.0)}))
    assert _position(conn, position["id"])["status"] == "open"
    run(conn, dec(4, 15, 50), quiet, view({"DIPX": flat(dec(4, 15, 45), 104.0)}))  # before the last bar
    assert _position(conn, position["id"])["status"] == "open"

    run(conn, dec(4, 15, 56), quiet, view({"DIPX": Bar(dec(4, 15, 55), 104.0, 104.2, 103.8, 104.0)}))
    closed = _position(conn, position["id"])
    assert (closed["status"], closed["exit_reason"], closed["exit_price"]) == ("closed", "time stop", 103.95)
    assert _lines(closed, 5)[:2] == [
        "time stop: 10 trading days since the entry on 2026-11-19; sold on the 12:55 PM PT bar, close $104.00",
        "slippage −0.05% = $0.05 → $103.95",
    ]


def test_missed_time_stop_sells_at_the_next_fresh_bar(conn, caplog):
    position = _enter_dipx(conn)
    quiet = dip_meta([], {})
    run(conn, dec(7, 9, 40), quiet, view({"QQQ": flat(dec(7, 9, 35), 500.0)}))  # no DIPX bar yet: it waits
    assert _position(conn, position["id"])["status"] == "open"
    assert "DIPX" in caplog.text and "time stop" in caplog.text

    run(conn, dec(7, 9, 45), quiet, view({"DIPX": flat(dec(7, 9, 40), 101.0)}))
    closed = _position(conn, position["id"])
    assert (closed["exit_reason"], closed["exit_price"]) == ("time stop", 100.95)
    assert _lines(closed, 5)[0] == (
        "time stop: 10 trading days since the entry on 2026-11-19; sold on the 6:40 AM PT bar, close $101.00 "
        "(late: the 10th trading day was 2026-12-04)"
    )


def test_stop_wins_over_the_time_stop_on_the_same_bar(conn):
    position = _enter_dipx(conn)
    run(conn, dec(4, 15, 56), dip_meta([], {}), view({"DIPX": Bar(dec(4, 15, 55), 96.0, 96.2, 95.0, 95.5)}))
    closed = _position(conn, position["id"])
    assert (closed["exit_reason"], closed["exit_price"]) == ("stop", 95.05)


def test_claude_dip_positions_get_the_time_stop_too(conn):
    claude = _insert_position(conn, "claude", "UPCO", "dip", stop=90.0, target=120.0, at=pt(7, 0))
    run(conn, dec(4, 15, 50), meta(), view({"UPCO": flat(dec(4, 15, 45), 104.0)}))
    assert _position(conn, claude)["status"] == "open"
    run(conn, dec(4, 15, 56), meta(), view({"UPCO": flat(dec(4, 15, 55), 104.0)}))
    closed = _position(conn, claude)
    assert (closed["account"], closed["exit_reason"], closed["exit_price"]) == ("claude", "time stop", 103.95)


# --- The market view -------------------------------------------------------------


def test_stale_bar_fills_nothing(conn):
    loaded = _loaded([
        ("AAPL", pt(7, 0), 100.0, 101.0, 99.0, 100.5),    # 20 minutes old at 7:20
        ("MSFT", pt(7, 10), 50.0, 51.0, 49.0, 50.5),
        ("MSFT", pt(7, 15), 50.5, 50.8, 50.1, 50.2),      # 5 minutes old
        ("MSFT", pt(7, 25), 60.0, 60.0, 60.0, 60.0),      # after now: not seen yet
    ])
    market = market_view(loaded, pt(7, 20))
    assert market.bars == {"MSFT": Bar(pt(7, 15), 50.5, 50.8, 50.1, 50.2)}
    assert market.prices == {"AAPL": 100.5, "MSFT": 50.2}

    ensure_started(conn, pt(7, 20))
    place_order(
        conn, "rules", symbol="AAPL", side="buy", style="day", type="limit", price=101.0, stop=95.0, target=None,
        expires="today", session_date=TODAY, reason="rule", source="rules", why=[], where=[], now=pt(6, 50),
    )
    run(conn, pt(7, 20), meta(), market)
    assert open_positions(conn) == [] and _orders(conn, "AAPL")[0]["status"] == "open"


def test_market_view_has_no_bars_outside_the_regular_session(home):
    assert make_home_snapshot(home, FAKE_NOW)  # 5:45 AM PT: pre-market
    loaded = load_snapshot(paths().data)
    market = market_view(loaded, FAKE_NOW)
    assert market.bars == {}
    assert set(market.prices) == {"UPCO", "DOWNCO", "NEWCO", "LEVX", "SPY", "QQQ", "^VIX"}
    yesterday = date(2026, 11, 18)
    assert market.close_on("UPCO", yesterday) == pytest.approx(loaded.daily_for("UPCO")["close"].iloc[-1])
    assert market.close_on("UPCO", TODAY) is None  # no regular-session bars yet


# --- Trend orders -----------------------------------------------------------------


def test_rules_trend_orders_at_the_first_regular_cycle_only(conn):
    bars = {
        "AAA": bar(pt(6, 35), 100.0, 100.5, 99.8, 100.2),
        "BBB": bar(pt(6, 35), 109.0, 110.0, 108.5, 109.5),
        "CCC": flat(pt(6, 35), 99.0),
    }
    run(conn, pt(6, 35), trend_meta(), view(bars))

    [aaa] = open_positions(conn)
    assert (aaa["symbol"], aaa["account"], aaa["style"]) == ("AAA", "rules", "trend")
    assert aaa["entry_price"] == round(100.2 * 1.0005, 2) and aaa["stop"] == 98.0
    [buy_now] = _orders(conn, "AAA")
    assert (buy_now["type"], buy_now["cap"], buy_now["target"]) == ("market", pytest.approx(101.97), None)
    [bbb] = _orders(conn, "BBB")
    assert (bbb["status"], bbb["type"], bbb["price"], bbb["style"]) == ("open", "limit", 100.0, "trend")
    [ccc] = _orders(conn, "CCC")
    assert (ccc["status"], ccc["type"], ccc["price"]) == ("open", "close_above", pytest.approx(101.0))
    assert _orders(conn, "DDD") == []
    assert _lines(ccc, 1) == [
        "Trend plan, Buy only on a close above $101.00",
        "Setup: Near the 200-day · trend score 81 · Market: Risk-on",
        "Risk-on market: risk 1.0× · volatility unknown: risk 1.0× → 15% risk per trade",
    ]

    run(conn, pt(6, 40), trend_meta(), view({s: replace(b, ts=pt(6, 40)) for s, b in bars.items()}))
    assert len(_orders(conn)) == 3


def test_risk_off_blocks_new_trend_entries_but_not_day_trades(conn):
    armed = _arm_ccc(conn, 18)
    risk_off = trend_meta(mood="Risk-off", day_picks=["XYZ"], day_plans={"XYZ": day_plan("XYZ")})
    bars = {"AAA": flat(pt(6, 35), 100.2), "CCC": flat(pt(6, 35), 103.0), "XYZ": flat(pt(6, 35), 100.5)}
    run(conn, pt(6, 35), risk_off, view(bars))

    order = _order(conn, armed["id"])
    assert (order["status"], order["status_reason"]) == ("cancelled", "cancelled: market is Risk-off")
    assert open_positions(conn) == []
    assert [o["id"] for o in _orders(conn)] == [armed["id"]]  # nothing new
    assert get_note(conn, "trend_skipped").startswith("2026-11-19: no new trend entries")
    assert get_note(conn, "trend_skipped").endswith(risk_off["mood"]["line"])

    run(conn, pt(7, 0), risk_off, view({"XYZ": flat(pt(7, 0), 100.5)}))
    [day_order] = _orders(conn, "XYZ")
    assert (day_order["style"], day_order["status"]) == ("day", "open")

    run(conn, pt(6, 35, 20), trend_meta(trend_picks=(), on_deck=()), view({"XYZ": flat(pt(6, 35, 20), 100.5)}))
    assert get_note(conn, "trend_skipped") == ""


def test_risk_off_lifted_by_breadth_does_not_block_trend_entries(conn):
    """The Rules account acts on the adjusted mood: Risk-off on healthy breadth with VIX falling reads Mixed."""
    improving = trend_meta(mood="Mixed", trend_picks=("BBB",), on_deck=())
    improving["mood"] |= {"base_mood": "Risk-off", "adjusted_by": "improving breadth"}
    run(conn, pt(6, 35), improving, view({"BBB": flat(pt(6, 35), 109.0)}))
    [order] = _orders(conn, "BBB")
    assert order["status"] == "open" and get_note(conn, "trend_skipped") == ""


def test_mood_unknown_does_not_block_trend_entries(conn):
    unknown = trend_meta(mood="Unknown", trend_picks=("BBB",), on_deck=())
    run(conn, pt(6, 35), unknown, view({"BBB": flat(pt(6, 35), 109.0)}))
    [order] = _orders(conn, "BBB")
    assert order["status"] == "open"


def test_trend_step_4_says_where_the_stop_came_from(conn):
    run(conn, pt(6, 35), trend_meta(), view({"AAA": flat(pt(6, 35), 100.0), "BBB": flat(pt(6, 35), 109.0)}))
    [aaa] = _positions(conn, "AAA")
    assert _lines(aaa, 4) == [
        "initial stop $98.00 = the lower of the 50-day $99.00 − 0.5 × ATR $2.00 and the entry $100.00 − 1 × ATR",
        "no target",
    ]
    [ccc] = _orders(conn, "CCC")
    assert json.loads(ccc["levels_lines"]) == [
        "the lower of the trigger $101.00 − 1 × ATR $2.00 and the 20-day low $97.00"
    ]


def test_close_above_trigger_fills_at_the_next_open(conn):
    order = _arm_ccc(conn, 19)
    assert order["session_date"] == "2026-11-20"
    assert _lines(order, 2) == [
        "closed at $102.00 above the trigger $101.00; buys at the next session's first regular bar"
    ]

    deck = trend_meta(trend_picks=(), on_deck=("CCC",))
    run(conn, pt(6, 0, 20), deck, view({}))  # pre-market: the armed order waits
    assert _order(conn, order["id"])["status"] == "armed"

    run(conn, pt(6, 35, 20), deck, view({"CCC": bar(pt(6, 35, 20), 102.5, 103.4, 102.2, 103.0)}))
    [position] = open_positions(conn)
    assert (position["symbol"], position["style"], position["entry_price"]) == ("CCC", "trend", 103.05)
    assert any("closed above the trigger at the last close" in line for line in _lines(position, 2))
    assert len(_orders(conn, "CCC")) == 1


def test_close_above_not_met_expires(conn):
    deck = trend_meta(trend_picks=(), on_deck=("CCC",))
    run(conn, pt(6, 35), deck, view({"CCC": flat(pt(6, 35), 99.0)}))
    run(conn, pt(13, 5), deck, view({}, closes={("CCC", TODAY): 100.5}))
    [order] = _orders(conn, "CCC")
    assert (order["status"], order["status_reason"]) == ("expired", "did not close above $101.00")


def test_armed_order_expires_if_the_next_session_is_missed(conn):
    armed = _arm_ccc(conn, 19)
    deck = trend_meta(trend_picks=(), on_deck=("CCC",))
    run(conn, pt(6, 35, 23), deck, view({"CCC": flat(pt(6, 35, 23), 103.0)}))
    order = _order(conn, armed["id"])
    assert (order["status"], order["status_reason"]) == ("expired", "the next session was missed")
    assert open_positions(conn) == []


def test_armed_order_expires_after_its_session_passes_with_no_regular_cycle(conn):
    armed = _arm_ccc(conn, 19)
    closes = {("CCC", date(2026, 11, 20)): 104.0}
    run(conn, pt(13, 5, 20), trend_meta(trend_picks=(), on_deck=("CCC",)), view({}, closes=closes))
    order = _order(conn, armed["id"])
    assert (order["status"], order["status_reason"]) == ("expired", "the next session was missed")


# --- Trailing stops ---------------------------------------------------------------


def _trend_row(symbol, ma50, atr=4.0):
    return {"symbol": symbol, "status": "ranked", "setup": "Uptrend", "total": 70.0, "ma50": ma50, "atr": atr}


def test_trailing_stop_waits_for_a_close_above_the_50_day_and_only_rises(conn):
    position_id = _insert_position(conn, "rules", "XYZ", "trend", stop=90.0, at=pt(7, 0, 18))

    trail_stops(conn, pt(13, 5, 18), meta(trend=[_trend_row("XYZ", 120.0)]), date(2026, 11, 18), lambda s, d: 100.0)
    assert _position(conn, position_id)["stop"] == 90.0

    trail_stops(conn, pt(13, 5), meta(trend=[_trend_row("XYZ", 120.0)]), TODAY, lambda s, d: 125.0)
    position = _position(conn, position_id)
    assert position["stop"] == pytest.approx(118.0)
    assert _lines(position, 4) == [
        "2026-11-19: trailed to $118.00 = the lower of the 50-day $120.00 − half a typical day's range and the "
        "close $125.00 − one typical day's range $4.00"
    ]

    trail_stops(conn, pt(13, 5, 20), meta(trend=[_trend_row("XYZ", 115.0)]), date(2026, 11, 20), lambda s, d: 116.0)
    assert _position(conn, position_id)["stop"] == pytest.approx(118.0)


def test_claude_positions_do_not_trail(conn):
    rules_id = _insert_position(conn, "rules", "XYZ", "trend", stop=90.0, at=pt(7, 0))
    claude_id = _insert_position(conn, "claude", "QRS", "trend", stop=90.0, at=pt(7, 0))
    closes = {("XYZ", TODAY): 125.0, ("QRS", TODAY): 125.0}
    run(conn, pt(13, 5), meta(trend=[_trend_row("XYZ", 120.0), _trend_row("QRS", 120.0)]), view({}, closes=closes))
    assert _position(conn, rules_id)["stop"] == pytest.approx(118.0)
    assert _position(conn, claude_id)["stop"] == 90.0


def test_position_in_a_removed_ticker_is_still_managed(conn):
    gone = _insert_position(conn, "rules", "GONE", "trend", stop=95.0, at=pt(6, 35))
    kept = _insert_position(conn, "rules", "OLD", "trend", stop=80.0, at=pt(6, 35))
    run(conn, pt(7, 0), meta(), view({"GONE": bar(pt(7, 0), 96.0, 96.5, 94.0, 94.5), "OLD": flat(pt(7, 0), 100.0)}))
    assert _position(conn, gone)["exit_reason"] == "trend stop"

    run(conn, pt(13, 5), meta(), view({}, closes={("OLD", TODAY): 150.0}))
    assert _position(conn, kept)["stop"] == 80.0


# --- The cycle --------------------------------------------------------------------


def _pending_market_buy():
    """Claude's orders file, handed over: one market buy of UPCO."""
    entry = {"symbol": "UPCO", "action": "buy", "style": "trend", "order": "market", "price": None, "stop": 95.0,
             "target": None, "expires": "gtc", "reason": "strong trend"}
    write_pending(paths().data, valid=[entry], dropped=[], started_at=pt(6, 10), model="claude-opus-5-5",
                  session_date=TODAY, plans={"trend": {}, "day": {}})


def test_cycle_applies_pending_orders_before_fills(conn, home):
    _pending_market_buy()
    run(conn, pt(6, 35), meta(), view({"UPCO": bar(pt(6, 35), 99.5, 100.4, 99.4, 100.0)}))
    [position] = open_positions(conn, "claude")
    assert (position["symbol"], position["style"], position["stop"]) == ("UPCO", "trend", 95.0)
    assert position["entry_price"] == round(100.0 * 1.0005, 2)
    assert _lines(position, 2)[0] == "market order"
    assert not (paths().data / PENDING_FILE).exists()


def test_a_failed_hand_over_never_skips_the_fills_or_exits(conn, home, monkeypatch, caplog):
    position_id = _insert_position(conn, "rules", "AAPL", "trend", stop=95.0, at=pt(6, 35))

    def broken(*args):
        raise RuntimeError("hand-over broke")

    monkeypatch.setattr("tracker.orders.apply_pending", broken)
    run(conn, pt(7, 0), meta(), view({"AAPL": bar(pt(7, 0), 96.0, 96.0, 94.0, 94.5)}))
    assert _position(conn, position_id)["exit_reason"] == "trend stop"
    assert "hand-over broke" in caplog.text


def test_pending_orders_wait_until_the_accounts_exist(conn, home):
    _pending_market_buy()
    saturday = pt(7, 0, 21)
    run(conn, saturday, meta(), view({"UPCO": flat(saturday, 100.0)}))
    assert (paths().data / PENDING_FILE).exists()
    assert _orders(conn) == []


def test_a_stop_claude_raises_mid_bar_is_judged_on_the_whole_bar(conn, home):
    # Ruled: the bar's low from before the stop moved still counts. That errs against the account.
    position_id = _insert_position(conn, "claude", "UPCO", "trend", stop=90.0, at=pt(6, 35))
    raise_it = {"symbol": "UPCO", "action": "update_stop", "stop": 95.0, "reason": "lock in"}
    write_pending(paths().data, valid=[raise_it], dropped=[], started_at=pt(7, 2), model="claude-opus-5-5",
                  session_date=TODAY, plans={"trend": {}, "day": {}})
    run(conn, pt(7, 5), meta(), view({"UPCO": bar(pt(7, 0), 96.0, 96.5, 94.5, 96.0)}))
    position = _position(conn, position_id)
    assert (position["exit_reason"], position["exit_price"]) == ("trend stop", round(95.0 * 0.9995, 2))


def test_accounts_wait_for_a_trading_day(conn):
    saturday = pt(7, 0, 21)
    run(conn, saturday, day_meta(["AAPL"], {"AAPL": day_plan("AAPL")}), view({"AAPL": flat(saturday, 101.0)}))
    assert started_on(conn) is None
    assert _equity_rows(conn) == {}
    assert _orders(conn) == []


def test_cycle_records_one_equity_point_per_regular_cycle(conn):
    run(conn, pt(6, 35), meta(), view({"QQQ": flat(pt(6, 35), 500.0)}))
    run(conn, pt(6, 40), meta(), view({"QQQ": flat(pt(6, 40), 501.0)}))
    run(conn, pt(6, 50), meta(), view({}, prices={"QQQ": 501.0}))  # no fresh bar: no fills, no point
    run(conn, pt(13, 5), meta(), view({}, prices={"QQQ": 502.0}))
    assert _equity_rows(conn) == {"rules": 3, "claude": 3}
    run(conn, pt(13, 10), meta(), view({}, prices={"QQQ": 502.0}))
    assert _equity_rows(conn) == {"rules": 3, "claude": 3}


# --- Starting at a past session's close ------------------------------------------------


def test_start_at_close_starts_both_accounts_at_that_close_with_qqq_as_the_baseline(conn):
    at = accounts_start_at_close(conn, date(2026, 11, 19), 612.34)

    assert at == datetime(2026, 11, 19, 16, 0, tzinfo=ET)
    assert started_on(conn) == date(2026, 11, 19)
    for name in ("rules", "claude"):
        view_ = account_view(conn, name, {})
        assert (view_["cash"], view_["equity"], view_["started_on"]) == (100_000.0, 100_000.0, date(2026, 11, 19))
    assert equity_series(conn) == [
        {"t": "2026-11-19T16:00:00-05:00", "rules": 100_000.0, "claude": 100_000.0, "qqq": 100_000.0,
         "gap_before": False},
    ]
    assert conn.execute("SELECT DISTINCT qqq FROM equity").fetchall()[0][0] == 612.34


def test_start_at_close_uses_an_early_close():
    assert accounts_start_at_close(connect(":memory:"), date(2026, 11, 27), 600.0) == datetime(
        2026, 11, 27, 13, 0, tzinfo=ET)


@pytest.mark.parametrize(
    ("day", "qqq", "message"),
    [
        (date(2026, 11, 21), 600.0, "2026-11-21 is not a trading day"),
        (date(2026, 11, 19), float("nan"), "QQQ's close must be a price"),
        (date(2026, 11, 19), 0.0, "QQQ's close must be a price"),
    ],
)
def test_start_at_close_refuses_bad_input(conn, day, qqq, message):
    with pytest.raises(ValueError, match=message):
        accounts_start_at_close(conn, day, qqq)
    assert started_on(conn) is None and _equity_rows(conn) == {}


def test_start_at_close_refuses_accounts_that_already_started(conn):
    assert ensure_started(conn, pt(7, 0, 18))
    with pytest.raises(ValueError, match="the accounts have already started"):
        accounts_start_at_close(conn, date(2026, 11, 19), 600.0)
    assert started_on(conn) == date(2026, 11, 18)


def test_the_loop_leaves_the_start_session_alone_and_trades_the_next_one(conn, home):
    # Started at Thursday's close from the snapshot, the loop's late-evening cycle adds nothing; Friday trades.
    loaded = _evening_snapshot(home)
    at, qqq = start_at_close(conn, date(2026, 11, 19), loaded, now=pt(23, 30))
    assert at == datetime(2026, 11, 19, 16, 0, tzinfo=ET)
    assert qqq == market_view(loaded, pt(23, 30)).close_on("QQQ", date(2026, 11, 19))

    run(conn, pt(23, 35), meta(), view({}, prices={"QQQ": qqq * 1.01}))
    assert _equity_rows(conn) == {"rules": 1, "claude": 1}
    assert get_note(conn, "close_done") == "2026-11-19"

    run(conn, pt(6, 35, 20), meta(), view({"QQQ": flat(pt(6, 35, 20), qqq * 1.02)}))
    assert _equity_rows(conn) == {"rules": 2, "claude": 2}
    assert equity_series(conn)[-1]["qqq"] == pytest.approx(102_000.0)


def test_start_at_close_waits_for_the_close(conn, home):
    with pytest.raises(ValueError, match="2026-11-19's close has not happened yet"):
        start_at_close(conn, date(2026, 11, 19), _evening_snapshot(home), now=pt(12, 59))
    assert started_on(conn) is None


def test_start_at_close_needs_qqq_on_that_day(conn, home):
    with pytest.raises(ValueError, match="the snapshot has no regular-session QQQ close on 2026-11-20"):
        start_at_close(conn, date(2026, 11, 20), _evening_snapshot(home), now=pt(23, 0, 20))
    assert started_on(conn) is None


def test_start_command(home, capsys):
    _evening_snapshot(home)
    assert simulate_main(["--start", "2026-11-19"], now=pt(23, 30)) == 0
    out = capsys.readouterr().out
    assert out.startswith("Started both accounts with $100,000.00 at Thu 2026-11-19 4:00 PM ET; QQQ baseline $")
    check = connect()
    try:
        assert started_on(check) == date(2026, 11, 19)
    finally:
        check.close()

    assert simulate_main(["--start", "2026-11-19"], now=pt(23, 31)) == 1
    assert "Not started: the accounts have already started" in capsys.readouterr().out


def test_start_command_without_a_snapshot(home, capsys):
    assert simulate_main(["--start", "2026-11-19"], now=pt(23, 30)) == 1
    assert "Not started: there is no saved snapshot" in capsys.readouterr().out
    assert not (home / "data" / "accounts.db").exists()


def _evening_snapshot(home):
    """A fake snapshot holding all of Thursday's regular session (the fakes' "today" ends before the open, so it
    is saved early on Friday) and none of Friday's."""
    assert make_home_snapshot(home, pt(5, 0, 20))
    return load_snapshot(paths().data)


# --- Regime sizing and the heat cap (tracker.regime) ------------------------------------------------------------


def test_a_mixed_market_scales_the_rules_day_risk_and_logs_why(conn):
    run(conn, pt(7, 0), day_meta(["XYZ"], {"XYZ": day_plan("XYZ")}, mood="Mixed"), view({"XYZ": flat(pt(7, 0), 100.5)}))
    [order] = _orders(conn, "XYZ")
    assert order["risk_fraction"] == pytest.approx(0.09) and order["heat_cap"] == 0.30
    assert _lines(order, 1)[-1] == (
        "Mixed market: risk 0.6× · volatility unknown: risk 1.0× → 15% × 0.6 = 9% risk per trade"
    )
    run(conn, pt(7, 5), day_meta(["XYZ"], {"XYZ": day_plan("XYZ")}, mood="Mixed"),
        view({"XYZ": bar(pt(7, 5), 100.5, 100.6, 99.9, 100.1)}))
    [position] = _positions(conn, "XYZ")
    assert _lines(position, 3)[1] == "risk budget: 9% = $9,000.00"


def test_high_volatility_scales_the_risk_on_top_of_the_mood(conn):
    m = day_meta(["XYZ"], {"XYZ": day_plan("XYZ")}, mood="Mixed")
    m["volatility"] = {"XYZ": {"atr_pct": 0.042, "label": "High", "factor": 0.7}}
    run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}))
    [order] = _orders(conn, "XYZ")
    assert order["risk_fraction"] == pytest.approx(0.063)
    assert _lines(order, 1)[-1] == (
        "Mixed market: risk 0.6× · volatility High (ATR 4.2% of the price): risk 0.7× → 15% × 0.42 = 6.3% risk per trade"
    )


def test_risk_off_day_trades_go_on_at_04(conn):
    run(conn, pt(7, 0), day_meta(["XYZ"], {"XYZ": day_plan("XYZ")}, mood="Risk-off"), view({"XYZ": flat(pt(7, 0), 100.5)}))
    [order] = _orders(conn, "XYZ")
    assert order["status"] == "open" and order["risk_fraction"] == pytest.approx(0.06)


def test_a_mixed_market_skips_a_day_plan_short_of_the_tighter_reward_to_risk(conn):
    plans = {"XYZ": day_plan("XYZ", target=101.6)}  # reward:risk 1.6: enough on Risk-on days, not on Mixed ones
    run(conn, pt(7, 0), day_meta(["XYZ"], plans, mood="Mixed"), view({"XYZ": flat(pt(7, 0), 100.5)}))
    [order] = _orders(conn, "XYZ")
    assert (order["status"], order["style"]) == ("rejected", "day")
    assert order["status_reason"] == "Mixed market: reward:risk 1.60 is below the 1.75 it needs"
    run(conn, pt(7, 5), day_meta(["XYZ"], plans, mood="Mixed"), view({"XYZ": flat(pt(7, 5), 100.5)}))
    assert len(_orders(conn, "XYZ")) == 1  # not tried again this session

    run(conn, pt(7, 0, 20), day_meta(["XYZ"], plans), view({"XYZ": flat(pt(7, 0, 20), 100.5)}))
    assert _orders(conn, "XYZ")[-1]["status"] == "open"  # Risk-on the next day: 1.6 is enough


def test_risk_off_dips_need_a_reward_to_risk_of_1_75(conn):
    # the rebound upgrade: dips start from their plan's 1.25, so Risk-off asks 1.75 (it was 2.0, as day buys)
    dip = dict(DIP_PLAN, reward_risk=1.7)
    run(conn, pt(7, 0), meta(mood="Risk-off", dip_picks=["DIPX"], dip_plans={"DIPX": dip}, dip=[DIP_ROW]),
        view({"DIPX": flat(pt(7, 0), 99.0)}))
    [order] = _orders(conn, "DIPX")
    assert (order["status"], order["style"]) == ("rejected", "dip")
    assert order["status_reason"] == "Risk-off market: reward:risk 1.70 is below the 1.75 it needs"


def test_mixed_trend_orders_are_sized_down_too(conn):
    run(conn, pt(6, 35), trend_meta(mood="Mixed", trend_picks=("BBB",), on_deck=()), view({"BBB": flat(pt(6, 35), 109.0)}))
    [order] = _orders(conn, "BBB")
    assert order["status"] == "open" and order["risk_fraction"] == pytest.approx(0.09) and order["heat_cap"] == 0.30


def test_the_rules_account_skips_a_buy_with_no_room_under_the_heat_cap(conn):
    # 10 shares of a $100 stock on a stop at -$3,500: $36,000 at risk, over the heat cap of $30,300
    _insert_position(conn, "rules", "WIDE", "trend", stop=-3_500.0, at=pt(6, 35))
    run(conn, pt(7, 0), day_meta(["XYZ"], {"XYZ": day_plan("XYZ")}), view({"XYZ": flat(pt(7, 0), 100.5)}))
    [order] = _orders(conn, "XYZ")
    assert order["status"] == "rejected" and order["status_reason"].startswith("portfolio heat 35.6% of equity")
    assert account_view(conn, "rules", {})["heat"]["fraction"] == pytest.approx(36_000 / 101_000)


def test_claude_orders_keep_their_own_sizing(conn):
    ensure_started(conn, pt(7, 0))
    place_order(conn, "claude", symbol="XYZ", side="buy", style="day", type="limit", price=100.0, stop=99.0,
                target=None, expires="today", session_date=TODAY, reason="r", source="claude", why=["w"], where=[],
                now=pt(7, 0))
    run(conn, pt(7, 5), day_meta([], {}, mood="Risk-off"), view({"XYZ": bar(pt(7, 5), 100.5, 100.6, 99.9, 100.1)}))
    [order] = _orders(conn, "XYZ")
    assert order["heat_cap"] is None and order["risk_fraction"] is None


# --- Discount ladders ------------------------------------------------------------------------------


DISC_PLAN = asdict(discount_plan("DISC", price=75.0, high_52w=100.0, atr=3.0, quality=(True, "quality 90")))


def disc_meta(mood="Risk-on", **more):
    trend = [{"symbol": "DISC", "status": "ranked", "setup": "Downtrend", "total": 40.0, "ma50": 85.0, "atr": 3.0}]
    return meta(mood=mood, trend=trend) | {"discount_picks": ["DISC"], "discount_plans": {"DISC": DISC_PLAN}} | more


def test_rules_orders_a_discount_ladder_one_order_per_tranche_even_risk_off(conn):
    run(conn, pt(7, 0), disc_meta(mood="Risk-off"), view({"DISC": flat(pt(7, 0), 75.0)}))
    orders = _orders(conn, "DISC")
    assert [(o["type"], o["price"]) for o in orders[:1]] == [("market", None)]
    assert [(o["type"], o["price"]) for o in orders[1:]] == [("limit", 70.0), ("limit", 60.0)]
    for o in orders:
        assert o["style"] == "discount" and o["stop"] == pytest.approx(51.25) and o["heat_cap"] == 0.30
        assert o["position_cap"] == pytest.approx(0.25 / 3) and o["risk_fraction"] == pytest.approx(0.15 * 0.4 / 3)
    assert [json.loads(o["ladder"])["tranche"] for o in orders] == [1, 2, 3]
    run(conn, pt(7, 5), disc_meta(mood="Risk-off"), view({"DISC": flat(pt(7, 5), 75.0)}))
    [position] = _positions(conn, "DISC")  # the market tranche fills on the next cycle's bar
    # Risk-off: 15% × 0.4 / 3 = 2% risk, $2,000 over $23.79 a share = 84 shares, under the $8,333 tranche cap
    assert position["shares"] == 84 and position["target"] == pytest.approx(84.1667, abs=1e-4)
    assert _lines(_order(conn, orders[0]["id"]), 1)[0].startswith("Discount ladder, tranche 1 of 3")


def test_held_tranches_keep_their_ladder_and_are_not_bought_again(conn):
    run(conn, pt(7, 0), disc_meta(), view({"DISC": flat(pt(7, 0), 75.0)}))
    run(conn, pt(7, 5), disc_meta(), view({"DISC": flat(pt(7, 5), 75.0)}))
    # the next session the plan has moved (a lower high), but the ladder held keeps its levels and stop
    moved = asdict(discount_plan("DISC", price=66.0, high_52w=90.0, atr=3.0))
    run(conn, pt(7, 0, day=20), disc_meta(discount_plans={"DISC": moved}), view({"DISC": flat(pt(7, 0, day=20), 72.0)}))
    today = [o for o in _orders(conn, "DISC") if o["session_date"] == "2026-11-20"]
    assert [(o["type"], o["price"], o["stop"]) for o in today] == [("limit", 70.0, 51.25), ("limit", 60.0, 51.25)]


def test_no_new_ladder_while_cooling_off(conn):
    _insert_position(conn, "rules", "DISC", "discount", stop=51.25, at=pt(7, 0, day=18))
    pos = _positions(conn, "DISC")[0]
    conn.execute("UPDATE positions SET status = 'closed', exit_at = ? WHERE id = ?",
                 (pt(8, 0, day=18).isoformat(), pos["id"]))
    conn.commit()
    run(conn, pt(7, 0), disc_meta(), view({"DISC": flat(pt(7, 0), 75.0)}))
    assert _orders(conn, "DISC") == []
    assert cooling_off(conn, "rules", "DISC", date(2026, 11, 19)) == date(2026, 12, 17)


def test_a_tranche_that_sold_its_part_trails_after_the_close(conn):
    run(conn, pt(7, 0), disc_meta(), view({"DISC": flat(pt(7, 0), 75.0)}))
    run(conn, pt(7, 5), disc_meta(), view({"DISC": flat(pt(7, 5), 75.0)}))
    run(conn, pt(9, 0), disc_meta(), view({"DISC": bar(pt(9, 0), 84.0, 85.0, 84.0, 84.5)}))
    rest = [p for p in _positions(conn, "DISC") if p["status"] == "open"]
    assert len(rest) == 1 and rest[0]["target"] is None and rest[0]["stop"] == pytest.approx(rest[0]["entry_price"])
    closes = {("DISC", date(2026, 11, 19)): 95.0}
    run(conn, pt(13, 30), disc_meta(), view({}, prices={"DISC": 95.0}, closes=closes))
    trailed = _position(conn, rest[0]["id"])
    assert trailed["stop"] == pytest.approx(95.0 - 3.5 * 3.0)
