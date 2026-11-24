"""Short selling in the accounts engine: cash-secured, no leverage, a borrow fee, and every rule mirrored."""

import json
import sqlite3
from datetime import datetime

import pytest

from tracker.accounts import (
    Bar,
    account_view,
    borrow_fee,
    buying_power,
    connect,
    cover_fill,
    ensure_started,
    equity_of,
    exit_fill,
    live_orders,
    open_positions,
    place_order,
    portfolio_heat,
    process_fills,
    raise_stop,
    short_fill,
    short_reserve,
    size_position,
    sizing_lines,
    tracker_fields,
)
from tracker.config import ACCOUNT_START_CASH, BORROW_FEE_RATE
from tracker.market import ET
from tracker.simulate import _close_missed_day_exits, _day_exits, _expire_day_buys

NOW = datetime(2026, 11, 19, 10, 0, tzinfo=ET)


def et(hour, minute, day=19):
    return datetime(2026, 11, day, hour, minute, tzinfo=ET)


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "a.db")
    yield connection
    connection.close()


def _short(conn, account="rules", **over):
    ensure_started(conn, NOW)
    order = dict(
        symbol="XYZ", side="short", style="day", type="trigger", price=100.0, stop=104.0, target=92.0,
        expires="today", session_date=NOW.date(), reason="rule", source="rules", why=["Day short"],
        where=["trigger = the 2-hour low"], now=NOW,
    )
    return place_order(conn, account, **(order | over))


def _filled(conn, **over):
    """A short of XYZ filled at $99.95 (the $100 trigger less slippage) on the 10:00 bar."""
    _short(conn, **over)
    process_fills(conn, NOW, {"XYZ": Bar(NOW, 101.0, 101.2, 99.5, 100.4)}, {"XYZ": 100.4})
    [position] = open_positions(conn)
    return position


def _log(row):
    return json.loads(row["log"])


def _lines(log, step):
    return [line for entry in log if entry["step"] == step for line in entry["lines"]]


def _cash(conn):
    return conn.execute("SELECT cash FROM accounts WHERE name = 'rules'").fetchone()["cash"]


# --- Fill rules -------------------------------------------------------------------


def test_short_limit_fills_on_a_rally_up_to_it():
    bar = Bar(NOW, 99.0, 101.0, 98.5, 100.5)
    fill, lines = short_fill("limit", 100.0, bar)
    assert fill == round(100.5 * 0.9995, 2)  # the better of the limit and the close, less slippage
    assert short_fill("limit", 102.0, bar) is None
    assert "short limit" in lines[0]


def test_short_trigger_fills_on_a_break_below_it():
    bar = Bar(NOW, 101.0, 101.2, 99.5, 100.4)
    fill, _ = short_fill("trigger", 100.0, bar)
    assert fill == round(100.0 * 0.9995, 2)  # min(trigger, close), less slippage: a sale gets less
    assert short_fill("trigger", 99.0, bar) is None
    assert short_fill("market", None, bar)[0] == round(100.4 * 0.9995, 2)


def test_cover_fills_pay_slippage_upward():
    bar = Bar(NOW, 95.0, 96.0, 94.0, 95.5)
    assert cover_fill("market", None, bar)[0] == round(95.5 * 1.0005, 2)
    assert cover_fill("limit", 94.5, bar)[0] == round(94.5 * 1.0005, 2)
    assert cover_fill("limit", 93.0, bar) is None


def test_short_exits_stop_above_target_below_and_the_stop_wins():
    both = Bar(NOW, 100.0, 105.0, 91.0, 98.0)
    kind, fill, _ = exit_fill(104.0, 92.0, both, "short")
    assert kind == "stop" and fill == round(104.0 * 1.0005, 2)
    kind, fill, _ = exit_fill(104.0, 92.0, Bar(NOW, 95, 96, 91.5, 93.0), "short")
    assert kind == "target" and fill == round(92.0 * 1.0005, 2)
    assert exit_fill(104.0, 92.0, Bar(NOW, 99, 103, 95, 100), "short") is None


# --- Sizing -----------------------------------------------------------------------


def test_short_sizing_risks_the_stop_above_the_entry():
    s = size_position(100_000, 100_000, 100.0, 104.0, side="short")
    assert s.risk_per_share == 4.0
    assert s.risk_shares == 3750  # 15% of $100,000 / $4
    assert s.cash_shares == 1000  # the reserve: 100% of the value, no leverage
    assert s.shares == 1000 and s.binding == "cash"
    lines = sizing_lines(s, 100.0, 104.0)
    assert any("stop − entry" in line for line in lines)
    assert any("reserves 100% of its value" in line for line in lines)
    assert any("set aside as the reserve" in line for line in lines)


def test_short_with_a_stop_below_the_entry_sizes_to_nothing():
    assert size_position(100_000, 100_000, 100.0, 96.0, side="short").shares == 0


# --- Opening, equity and the reserve ------------------------------------------------


def test_a_short_fills_reserves_its_value_and_logs_the_side(conn):
    position = _filled(conn, stop=101.0)
    assert position["side"] == "short"
    assert position["entry_price"] == 99.95
    shares = position["shares"]
    assert shares == 1000  # $100,000 of buying power at $99.95 (risk allows 15,000 / 1.05)
    assert _cash(conn) == pytest.approx(ACCOUNT_START_CASH - shares * 99.95)
    log = _log(position)
    assert any("sell-short trigger order" in line for line in _lines(log, 2))
    assert any("set aside as the reserve" in line for line in _lines(log, 3))


def test_equity_is_cash_plus_longs_less_the_cost_to_cover(conn):
    position = _filled(conn)
    shares, entry = position["shares"], position["entry_price"]
    # same day: no borrow fee yet
    assert equity_of(conn, "rules", {"XYZ": 90.0}, NOW) == pytest.approx(
        ACCOUNT_START_CASH + (entry - 90.0) * shares, abs=0.01
    )
    assert equity_of(conn, "rules", {"XYZ": 110.0}, NOW) == pytest.approx(
        ACCOUNT_START_CASH - (110.0 - entry) * shares, abs=0.01
    )


def test_the_reserve_is_marked_to_market_and_buying_power_follows(conn):
    position = _filled(conn, stop=130.0, target=None)
    shares, entry = position["shares"], position["entry_price"]
    free = _cash(conn)
    assert short_reserve(conn, "rules", {"XYZ": 120.0}) == pytest.approx(shares * 120.0)
    assert buying_power(conn, "rules", {"XYZ": 120.0}, NOW) == pytest.approx(free - (120.0 - entry) * shares)
    assert buying_power(conn, "rules", {"XYZ": 90.0}, NOW) == pytest.approx(free + (entry - 90.0) * shares)


def test_a_short_never_takes_buying_power_below_zero(conn):
    _filled(conn, stop=101.0)  # takes all the buying power
    assert buying_power(conn, "rules", {"XYZ": 99.95}, NOW) >= 0
    place_order(
        conn, "rules", symbol="ABC", side="short", style="day", type="market", price=None, stop=90.0, target=None,
        expires="today", session_date=NOW.date(), reason="r", source="rules", why=["w"], where=[], now=NOW,
    )
    later = et(10, 5)
    process_fills(conn, later, {"ABC": Bar(later, 80, 80, 80, 80)}, {"ABC": 80.0, "XYZ": 99.95})
    assert len(open_positions(conn)) == 1
    [rejected] = conn.execute("SELECT * FROM orders WHERE symbol = 'ABC'").fetchall()
    assert rejected["status"] == "rejected" and rejected["status_reason"] == "no cash"


def test_a_short_is_not_exited_on_its_entry_bar(conn):
    _short(conn)
    process_fills(conn, NOW, {"XYZ": Bar(NOW, 101.0, 105.0, 99.5, 100.4)}, {"XYZ": 100.4})
    [position] = open_positions(conn)  # the bar crossed the stop too: one bar can't say which came first
    assert position["status"] == "open"


def test_a_short_stopped_out_pays_slippage_and_the_borrow_fee(conn):
    position = _filled(conn)
    shares, entry = position["shares"], position["entry_price"]
    cash_before = _cash(conn)
    later = et(10, 0, day=23)  # four calendar days later
    process_fills(conn, later, {"XYZ": Bar(later, 103, 105, 102.5, 104.5)}, {"XYZ": 104.5})
    closed = conn.execute("SELECT * FROM positions").fetchone()
    fill = round(104.5 * 1.0005, 2)  # max(stop, close), bought back higher
    fee = round(shares * entry * BORROW_FEE_RATE * 4 / 365, 2)
    assert closed["exit_reason"] == "stop" and closed["exit_price"] == fill
    assert closed["borrow_fee"] == fee
    assert closed["pnl"] == pytest.approx(round((entry - fill) * shares - fee, 2))
    assert _cash(conn) == pytest.approx(cash_before + shares * entry + closed["pnl"], abs=0.01)
    step5 = _lines(_log(closed), 5)
    assert any("bought back to cover" in line for line in step5)
    assert any("borrow fee" in line and "4 days" in line for line in step5)


def test_a_short_at_its_target_is_a_gain(conn):
    position = _filled(conn)
    later = et(11, 0)
    process_fills(conn, later, {"XYZ": Bar(later, 95, 95.5, 91.0, 91.5)}, {"XYZ": 91.5})
    closed = conn.execute("SELECT * FROM positions").fetchone()
    assert closed["exit_reason"] == "target"
    assert closed["pnl"] > 0
    assert closed["pnl"] == pytest.approx(round((position["entry_price"] - round(91.5 * 1.0005, 2)) * position["shares"], 2))
    view = account_view(conn, "rules", {}, later)
    assert view["trades"][0]["side"] == "short" and view["trades"][0]["pnl_pct"] > 0
    assert view["stats"]["short"]["trades"] == 1


def test_borrow_fee_counts_calendar_days():
    assert borrow_fee(100, 50.0, et(10, 0), et(15, 0)) == 0
    assert borrow_fee(100, 50.0, et(10, 0), et(9, 0, day=20)) == round(5000 * 0.005 / 365, 2)


def test_the_day_trade_end_of_day_close_covers_a_day_short(conn):
    _filled(conn)
    last = et(15, 55)
    _day_exits(conn, last, {"XYZ": Bar(last, 98, 98.5, 97.5, 98.0)})
    closed = conn.execute("SELECT * FROM positions").fetchone()
    assert closed["exit_reason"] == "end of day"
    assert closed["exit_price"] == round(98.0 * 1.0005, 2)
    assert any("bought to cover" in line for line in _lines(_log(closed), 5))


def test_a_missed_end_of_day_cover_closes_late_and_higher(conn):
    _filled(conn)

    class Market:
        prices = {"XYZ": 97.0}

        @staticmethod
        def close_on(symbol, day):
            return 98.0

    _close_missed_day_exits(conn, et(9, 0, day=20), Market)
    closed = conn.execute("SELECT * FROM positions").fetchone()
    assert closed["exit_reason"] == "end of day (late)" and closed["exit_price"] == round(98.0 * 1.0005, 2)


def test_day_shorts_expire_on_the_last_bar_like_day_buys(conn):
    _short(conn)
    _expire_day_buys(conn, et(15, 55))
    assert live_orders(conn) == []


def test_a_cover_order_buys_the_short_back(conn):
    _filled(conn)
    place_order(
        conn, "rules", symbol="XYZ", side="cover", style="day", type="market", price=None, stop=None, target=None,
        expires="today", session_date=NOW.date(), reason="cover", source="claude", why=["Claude covers"],
        where=[], now=NOW,
    )
    later = et(10, 30)
    process_fills(conn, later, {"XYZ": Bar(later, 99, 99.5, 98.5, 99.0)}, {"XYZ": 99.0})
    closed = conn.execute("SELECT * FROM positions").fetchone()
    assert closed["status"] == "closed" and closed["exit_reason"] == "cover order"
    assert closed["exit_price"] == round(99.0 * 1.0005, 2)


def test_a_sell_order_never_closes_a_short(conn):
    _filled(conn)
    place_order(
        conn, "rules", symbol="XYZ", side="sell", style="day", type="market", price=None, stop=None, target=None,
        expires="today", session_date=NOW.date(), reason="sell", source="claude", why=["w"], where=[], now=NOW,
    )
    later = et(10, 30)
    process_fills(conn, later, {"XYZ": Bar(later, 99, 99.5, 98.5, 99.0)}, {"XYZ": 99.0})
    assert open_positions(conn)[0]["status"] == "open"
    order = conn.execute("SELECT * FROM orders WHERE side = 'sell'").fetchone()
    assert order["status"] == "cancelled"


def test_a_short_stop_only_moves_down(conn):
    position = _filled(conn)
    assert not raise_stop(conn, position["id"], 106.0, "looser", NOW)
    assert raise_stop(conn, position["id"], 101.0, "tighter", NOW)
    assert open_positions(conn)[0]["stop"] == 101.0


def test_a_short_is_rejected_on_a_name_held_long(conn):
    ensure_started(conn, NOW)
    place_order(
        conn, "rules", symbol="XYZ", side="buy", style="day", type="market", price=None, stop=90.0, target=None,
        expires="today", session_date=NOW.date(), reason="r", source="rules", why=["w"], where=[], now=NOW,
    )
    process_fills(conn, NOW, {"XYZ": Bar(NOW, 100, 100, 100, 100)}, {"XYZ": 100.0})
    _short(conn, type="market", price=None, target=None)
    later = et(10, 5)
    process_fills(conn, later, {"XYZ": Bar(later, 100, 100, 100, 100)}, {"XYZ": 100.0})
    order = conn.execute("SELECT * FROM orders WHERE side = 'short'").fetchone()
    assert order["status"] == "rejected" and order["status_reason"] == "held on the other side"


def test_short_orders_check_their_levels(conn):
    with pytest.raises(ValueError):
        _short(conn, stop=None)
    with pytest.raises(ValueError):
        _short(conn, type="close_above")
    with pytest.raises(ValueError):
        _short(conn, style="discount")
    _short(conn, stop=99.0)  # placed, but a stop under the fill is rejected when it fills
    process_fills(conn, NOW, {"XYZ": Bar(NOW, 101.0, 101.2, 99.5, 100.4)}, {"XYZ": 100.4})
    order = conn.execute("SELECT * FROM orders").fetchone()
    assert order["status"] == "rejected" and "not above" in order["status_reason"]


def test_heat_counts_a_short_risk_above_the_entry(conn):
    position = _filled(conn)
    heat = portfolio_heat(conn, "rules", {"XYZ": position["entry_price"]})
    assert heat["open"] == pytest.approx((104.0 - position["entry_price"]) * position["shares"])


def test_pending_shorts_count_in_the_heat(conn):
    _short(conn, type="limit", price=100.0)
    heat = portfolio_heat(conn, "rules", {"XYZ": 98.0})
    assert heat["pending"] == pytest.approx(1000 * 4.0)  # 1,000 shares (cash) × $4 of risk


def test_tracker_fields_read_a_short_the_right_way_round(conn):
    position = _filled(conn)
    entry = position["entry_price"]
    fields = tracker_fields(position, 96.0, NOW)
    assert fields["side"] == "short"
    assert fields["r_multiple"] == pytest.approx((entry - 96.0) / (104.0 - entry))
    assert fields["to_stop"] == pytest.approx((104.0 - 96.0) / 96.0)
    assert fields["to_target"] == pytest.approx((96.0 - 92.0) / 96.0)


def test_the_account_view_shows_the_side_reserve_and_buying_power(conn):
    position = _filled(conn)
    view = account_view(conn, "rules", {"XYZ": 98.0}, NOW)
    [shown] = view["positions"]
    assert shown["side"] == "short"
    assert shown["pnl"] == pytest.approx(round((position["entry_price"] - 98.0) * position["shares"], 2))
    assert shown["reserve"] == pytest.approx(position["shares"] * 98.0)
    assert view["short_reserve"] == pytest.approx(position["shares"] * 98.0)
    assert view["buying_power"] > view["cash"]  # the short is in profit: its reserve shrank


def test_an_old_database_gains_the_side_column_and_its_positions_stay_long(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE positions (id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, symbol TEXT NOT NULL, "
        "style TEXT NOT NULL, shares INTEGER NOT NULL, entry_price REAL NOT NULL, entry_at TEXT NOT NULL, "
        "entry_bar_ts TEXT, stop REAL NOT NULL, initial_stop REAL NOT NULL, target REAL, status TEXT NOT NULL, "
        "exit_price REAL, exit_at TEXT, exit_reason TEXT, pnl REAL, entry_reason TEXT NOT NULL DEFAULT '', "
        "order_id INTEGER, log TEXT NOT NULL DEFAULT '[]');"
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, stop, initial_stop, status) "
        "VALUES ('rules', 'AAPL', 'trend', 10, 100.0, '2026-11-18T10:00:00-05:00', 90.0, 90.0, 'open');"
    )
    old.commit()
    old.close()
    conn = connect(path)
    try:
        [row] = conn.execute("SELECT * FROM positions").fetchall()
        assert row["side"] == "long" and row["borrow_fee"] is None
        assert row["shares"] == 10 and row["entry_price"] == 100.0  # untouched
    finally:
        conn.close()


# --- Short plans ------------------------------------------------------------------

from tracker.plans import Plan, choose_plan, day_short_levels, trend_short_plan  # noqa: E402


def test_trend_short_on_a_rally_to_the_50_day():
    plan = trend_short_plan("X", "Downtrend", price=95.0, ma50=97.0, atr=4.0, low_20d=90.0)
    assert (plan.side, plan.kind, plan.order, plan.status) == ("short", "short_rally", "limit", "ok")
    assert plan.entry == 97.0 and plan.stop == 99.0  # half a range above the 50-day
    assert plan.target == pytest.approx(97.0 - 2 * 2.0)
    assert plan.line == "Short a rally to $97.00 · stop $99.00 · cover at $93.00"
    assert "sell short on a rally" in plan.rule


def test_trend_short_on_a_break_below_the_20_day_low():
    plan = trend_short_plan("X", "Breaking down", price=90.0, ma50=100.0, atr=3.0, low_20d=89.0)
    assert (plan.kind, plan.order, plan.status) == ("short_break", "trigger", "ok")
    assert plan.entry == pytest.approx(89.0 * 0.999)
    assert plan.stop == pytest.approx(plan.entry + 3.0)
    assert plan.target == pytest.approx(plan.entry - 6.0)
    assert plan.headline.startswith("Short below $88.91")


def test_no_trend_short_outside_the_short_setups_or_above_the_50_day():
    assert trend_short_plan("X", "Uptrend", price=110.0, ma50=100.0, atr=3.0, low_20d=95.0).status == "no_buy"
    assert trend_short_plan("X", "Breaking down", price=101.0, ma50=100.0, atr=3.0, low_20d=95.0).status == "no_buy"
    assert trend_short_plan("X", "Downtrend", price=float("nan"), ma50=100.0, atr=3.0, low_20d=95.0).status == "no_plan"


def test_a_trend_short_risking_too_much_waits():
    plan = trend_short_plan("X", "Downtrend", price=20.0, ma50=30.0, atr=4.0, low_20d=19.0)
    assert plan.status == "wait"


def _day_short(**over):
    values = dict(price=98.0, vwap=100.0, slope=-0.01, window_low=97.0, window_high=99.5, avg_abs_change=0.2,
                  atr=3.0, prev_close=95.0, day_low=96.0)
    return day_short_levels("X", **(values | over))


def test_day_short_on_a_failed_vwap_retest():
    plan = _day_short()
    assert (plan.side, plan.kind, plan.order) == ("short", "short_vwap", "limit")
    assert plan.entry == 99.5 and plan.stop == pytest.approx(100.0 + 0.05)  # above VWAP
    assert plan.target == 96.0  # the session low, the nearest level below
    assert plan.status == "ok" and "cover at $96.00" in plan.line


def test_day_short_on_a_flat_stock_breaks_the_2_hour_low():
    plan = _day_short(slope=0.0, price=98.0, vwap=98.2, window_low=97.5, window_high=98.6, day_low=90.0,
                      prev_close=99.0)
    assert (plan.kind, plan.order) == ("short_break", "trigger")
    assert plan.entry == pytest.approx(97.5 * 0.999) and plan.stop == 98.6
    assert plan.target == 90.0


def test_no_day_short_on_a_rising_stock_above_vwap():
    assert _day_short(slope=0.01, price=101.0).status == "no_buy"


def test_choose_plan_picks_a_short_where_no_buy_fits_and_lists_both():
    ok_short = Plan("X", "trend", "short_rally", "ok", side="short")
    no_buy = Plan("X", "trend", "none", "no_buy")
    ok_dip = Plan("X", "dip", "dip", "ok")
    assert choose_plan({"trend": no_buy, "short": ok_short}) == {"style": "short", "alternates": []}
    assert choose_plan({"trend": no_buy, "dip": ok_dip, "short": ok_short}) == {"style": "dip", "alternates": ["short"]}


# --- The Rules account's shorts ----------------------------------------------------

from dataclasses import asdict  # noqa: E402

from tracker import rules_account  # noqa: E402
from tracker.accounts import get_note, set_order_status  # noqa: E402
from tracker.invalidation import review_orders  # noqa: E402


def _meta(mood="Risk-off", **over):
    plan = trend_short_plan("XYZ", "Downtrend", price=95.0, ma50=97.0, atr=4.0, low_20d=90.0)
    meta = {
        "mood": {"mood": mood, "line": f"Market: {mood}"},
        "trend": [{"symbol": "XYZ", "status": "ranked", "setup": "Downtrend", "total": 20.0, "ma50": 97.0,
                   "atr": 4.0}],
        "short_plans": {"XYZ": asdict(plan)},
        "short_picks": ["XYZ"],
    }
    return meta | over


def _rules_orders(conn):
    return conn.execute("SELECT * FROM orders WHERE account = 'rules' ORDER BY id").fetchall()


def test_rules_shorts_its_short_picks_on_a_risk_off_day(conn):
    ensure_started(conn, NOW)
    rules_account.place_short_orders(conn, NOW, _meta("Risk-off"), {"XYZ": 95.0})
    [order] = _rules_orders(conn)
    assert (order["side"], order["style"], order["type"]) == ("short", "trend", "limit")
    assert order["price"] == 97.0 and order["stop"] == 99.0 and order["target"] == 93.0
    assert order["risk_fraction"] == pytest.approx(0.075)  # half size × Risk-off 1.0
    why = _lines(_log(order), 1)
    assert any("cash-secured" in line for line in why)
    assert any("Risk-off market: shorts 1.0×" in line for line in why)


def test_rules_shorts_smaller_on_a_mixed_day_and_not_at_all_on_risk_on(conn):
    ensure_started(conn, NOW)
    rules_account.place_short_orders(conn, NOW, _meta("Mixed"), {"XYZ": 95.0})
    [order] = _rules_orders(conn)
    assert order["risk_fraction"] == pytest.approx(0.075 * 0.6)
    set_order_status(conn, order["id"], "cancelled", "test", NOW)
    rules_account.place_short_orders(conn, NOW, _meta("Risk-on"), {"XYZ": 95.0})
    assert len(_rules_orders(conn)) == 1
    assert "no shorts" in get_note(conn, rules_account.SHORT_SKIPPED_NOTE)


def test_rules_never_shorts_a_name_it_holds_or_a_plan_that_is_not_ok(conn):
    ensure_started(conn, NOW)
    meta = _meta()
    meta["short_plans"]["XYZ"]["status"] = "wait"
    rules_account.place_short_orders(conn, NOW, meta, {"XYZ": 95.0})
    assert _rules_orders(conn) == []


def test_rules_day_shorts_follow_the_day_short_picks(conn):
    ensure_started(conn, NOW)
    plan = _day_short()
    meta = _meta() | {"day_short_plans": {"XYZ": asdict(plan) | {"stale": False}}, "day_short_picks": ["XYZ"]}
    rules_account.place_day_short_orders(conn, NOW, meta, {"XYZ": 98.0})
    [order] = _rules_orders(conn)
    assert (order["side"], order["style"], order["type"]) == ("short", "day", "limit")
    rules_account.place_day_short_orders(conn, NOW, meta, {"XYZ": 98.0})
    assert len(_rules_orders(conn)) == 1  # once per session


def test_a_trend_short_stop_trails_down_and_never_up(conn):
    position = _filled(conn, style="trend", target=None, stop=104.0)
    meta = {"trend": [{"symbol": "XYZ", "ma50": 98.0, "atr": 2.0}]}
    rules_account.trail_stops(conn, NOW, meta, NOW.date(), lambda s, d: 95.0)
    stop = open_positions(conn)[0]["stop"]
    assert stop == pytest.approx(max(98.0 + 0.5 * 2.0, 95.0 + 2.0))  # 99.0, down from 104
    rules_account.trail_stops(conn, NOW, meta, NOW.date(), lambda s, d: 97.5)  # higher: no move up
    assert open_positions(conn)[0]["stop"] == stop
    assert position["side"] == "short"


def test_an_unfilled_short_is_cancelled_when_the_price_rallies_through_its_stop(conn):
    ensure_started(conn, NOW)
    rules_account.place_short_orders(conn, NOW, _meta(), {"XYZ": 95.0})
    later = et(10, 5)
    review_orders(conn, later, _meta(), {"XYZ": Bar(later, 98, 99.5, 97.5, 99.2)}, tickers={})
    [order] = _rules_orders(conn)
    assert order["status"] == "cancelled" and "rallied" in order["status_reason"]


def test_an_unfilled_short_is_cancelled_by_a_strongly_positive_headline(conn):
    ensure_started(conn, NOW)
    rules_account.place_short_orders(conn, NOW, _meta(), {"XYZ": 95.0})
    later = et(10, 5)
    good = {"title": "XYZ wins a huge contract", "published": later.isoformat(), "compound": 0.8, "source": "Wire"}
    bad = {"title": "XYZ slumps", "published": later.isoformat(), "compound": -0.9, "source": "Wire"}
    meta = _meta() | {"headlines": {"XYZ": [bad]}}
    review_orders(conn, later, meta, {"XYZ": Bar(later, 95, 95.5, 94.5, 95.0)}, tickers={})
    assert _rules_orders(conn)[0]["status"] == "open"  # a negative headline helps a short
    meta = _meta() | {"headlines": {"XYZ": [good]}}
    review_orders(conn, later, meta, {"XYZ": Bar(later, 95, 95.5, 94.5, 95.0)}, tickers={})
    [order] = _rules_orders(conn)
    assert order["status"] == "cancelled" and "positive headline" in order["status_reason"]
