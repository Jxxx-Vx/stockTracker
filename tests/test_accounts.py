"""The simulated accounts engine (A11): sizing, fill rules, the SQLite store and the decision logs."""

import json
import sqlite3
from datetime import date, datetime

import pytest

from tracker.accounts import (
    ACCOUNTS,
    adds_tranche,
    DB_FILE,
    Bar,
    account_view,
    append_log,
    buy_fill,
    close_position,
    connect,
    connect_readonly,
    day_change,
    ensure_started,
    equity_of,
    equity_series,
    exit_fill,
    get_note,
    heat_skip,
    live_orders,
    open_positions,
    open_symbols,
    place_order,
    portfolio_heat,
    process_fills,
    raise_stop,
    record_equity,
    record_rejected,
    sell_fill,
    set_note,
    set_order_status,
    size_position,
    sizing_lines,
    started_on,
)
from tracker.market import ET

NOW = datetime(2026, 11, 19, 9, 35, tzinfo=ET)
BAR = Bar(NOW, 286.90, 287.30, 286.80, 287.10)


def et(hour, minute, day=19):
    return datetime(2026, 11, day, hour, minute, tzinfo=ET)


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "a.db")
    yield connection
    connection.close()


def _lines(log, step):
    """Every line logged under one step, in order."""
    return [line for entry in log if entry["step"] == step for line in entry["lines"]]


def _log(row):
    return json.loads(row["log"])


def _row(conn, table, row_id):
    return conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()


def _cash(conn, account):
    return conn.execute("SELECT cash FROM accounts WHERE name = ?", (account,)).fetchone()["cash"]


def _place(conn, account, **over):
    ensure_started(conn, NOW)
    order = dict(
        symbol="AAPL",
        side="buy",
        style="day",
        type="trigger",
        price=286.95,
        stop=283.76,
        target=293.65,
        expires="today",
        session_date=NOW.date(),
        reason="rule text",
        source="rules",
        why=["Day-trade plan, Down case"],
        where=["trigger = VWAP $286.95"],
        now=NOW,
    )
    return place_order(conn, account, **(order | over))


def _rules_order(conn, **over):
    return _place(conn, "rules", **over)


def _filled_aapl(conn):
    """The A11 example: the Rules account buys 348 AAPL at $287.24 on the 6:35 AM PT bar."""
    _rules_order(conn)
    process_fills(conn, NOW, {"AAPL": BAR}, {"AAPL": 287.10})
    [position] = open_positions(conn)
    return position


def _insert_position(conn, account, symbol, style, *, pnl=None, exit_at=None):
    """A position written straight to the table: open, or closed with the given P&L."""
    status = "open" if pnl is None else "closed"
    conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, entry_bar_ts, stop, "
        "initial_stop, status, pnl, exit_at, exit_reason) VALUES (?, ?, ?, 10, 100.0, ?, ?, 90.0, 90.0, ?, ?, ?, ?)",
        (account, symbol, style, NOW.isoformat(), NOW.isoformat(), status, pnl, exit_at,
         None if pnl is None else "target"),
    )
    conn.commit()


# --- Sizing ---------------------------------------------------------------------


def test_size_position_decision_log_example():
    s = size_position(100_000, 100_000, 287.24, 283.76)
    assert (s.risk_shares, s.cap_shares, s.cash_shares, s.shares, s.binding) == (4310, 348, 348, 348, "cash")
    assert s.dollars_at_risk == pytest.approx(1211.04) and s.pct_at_risk == pytest.approx(0.0121, abs=0.0001)
    lines = sizing_lines(s, 287.24, 283.76)
    assert lines[0] == "equity at the time: $100,000.00"
    assert lines[1] == "risk budget: 15% = $15,000.00"
    assert lines[2] == "risk per share = entry − stop = $287.24 − $283.76 = $3.48 → the risk limit allows 4,310 shares"
    assert lines[3] == "position cap: 100% of equity = $100,000.00 → 348 shares"
    assert lines[4] == "cash available: $100,000.00 → 348 shares"
    assert lines[5] == "chosen: 348 shares, limited by available cash"
    assert lines[6] == "at risk: $1,211.04 (1.2% of the account)"
    assert len(lines) == 7


def test_size_position_binding_limits():
    assert size_position(100_000, 100_000, 100, 50).binding == "risk" and size_position(100_000, 100_000, 100, 50).shares == 300
    assert size_position(100_000, 5_000, 100, 50).shares == 50 and size_position(100_000, 5_000, 100, 50).binding == "cash"
    assert size_position(100_000, 90, 100, 95).shares == 0
    s = size_position(100_000, 100_000, 100, 85)  # risk 1,000 = cap 1,000 = cash 1,000: cash wins the tie
    assert (s.risk_shares, s.cap_shares, s.cash_shares, s.binding) == (1000, 1000, 1000, "cash")
    # Cash above equity can't happen in an account; it isolates the cap here.
    assert size_position(100_000, 200_000, 100, 98).binding == "position cap"  # risk 7,500, cap 1,000, cash 2,000
    assert size_position(100_000, 200_000, 100, 85).binding == "position cap"  # risk 1,000 = cap 1,000: the cap wins
    chosen = sizing_lines(size_position(100_000, 100_000, 100, 50), 100, 50)[5]
    assert chosen == "chosen: 300 shares, limited by the risk budget"
    chosen = sizing_lines(size_position(100_000, 200_000, 100, 98), 100, 98)[5]
    assert chosen == "chosen: 1,000 shares, limited by the position cap"


def test_three_stop_outs_in_a_row():  # A11's example: $100k → $85k → $72k → $61k
    equity = 100_000.0
    for expected in (85_000, 72_250, 61_420):
        s = size_position(equity, equity, 100, 85)
        equity -= s.shares * 15
        assert equity == pytest.approx(expected, abs=20)


# --- Fill rules -----------------------------------------------------------------


def test_buy_trigger_fill():
    price, lines = buy_fill("trigger", 286.95, BAR)
    assert price == 287.24
    assert lines == ["trigger crossed; fill = max(trigger, bar close) = $287.10", "slippage +0.05% = $0.14 → $287.24"]


def test_buy_trigger_not_crossed():
    assert buy_fill("trigger", 287.31, BAR) is None


def test_buy_limit_fill():
    assert buy_fill("limit", 100, Bar(NOW, 100.3, 100.4, 99.8, 100.2)) == (
        100.05,
        ["limit reached; fill = min(limit, bar close) = $100.00", "slippage +0.05% = $0.05 → $100.05"],
    )
    assert buy_fill("limit", 100, Bar(NOW, 100.3, 100.4, 100.1, 100.2)) is None


def test_buy_market_fill():
    assert buy_fill("market", None, BAR) == (
        287.24,
        ["market order; fill = bar close = $287.10", "slippage +0.05% = $0.14 → $287.24"],
    )


def test_close_above_never_fills_from_a_bar():  # the cycle judges it on the session close (Task 7)
    assert buy_fill("close_above", 280.0, BAR) is None


def test_sell_fill():
    bar = Bar(NOW, 293.20, 293.70, 293.00, 293.60)
    assert sell_fill("limit", 293.65, bar) == (
        293.50,
        ["limit reached; fill = max(limit, bar close) = $293.65", "slippage −0.05% = $0.15 → $293.50"],
    )
    assert sell_fill("limit", 293.75, bar) is None
    assert sell_fill("market", None, bar) == (
        293.45,
        ["market order; fill = bar close = $293.60", "slippage −0.05% = $0.15 → $293.45"],
    )


def test_stop_fill():
    kind, price, lines = exit_fill(95, None, Bar(NOW, 96, 96.5, 94, 94.5))
    assert (kind, price) == ("stop", 94.45)
    assert lines == ["stop hit; fill = min(stop, bar close) = $94.50", "slippage −0.05% = $0.05 → $94.45"]
    assert exit_fill(95, 105, Bar(NOW, 100, 101, 99, 100)) is None


def test_target_fill():
    assert exit_fill(283.76, 293.65, Bar(NOW, 293.20, 293.70, 293.00, 293.60)) == (
        "target",
        293.50,
        ["target hit; fill = max(target, bar close) = $293.65", "slippage −0.05% = $0.15 → $293.50"],
    )


def test_stop_wins_when_one_bar_crosses_both():
    kind, price, _ = exit_fill(95, 105, Bar(NOW, 100, 106, 94, 100))
    assert (kind, price) == ("stop", 94.95)


# --- Orders, positions and decision logs -----------------------------------------


def test_fill_opens_a_position_and_logs_price_and_size(conn):
    order_id = _rules_order(conn)
    assert [row["id"] for row in live_orders(conn, "rules")] == [order_id] and live_orders(conn, "claude") == []
    process_fills(conn, NOW, {"AAPL": BAR}, {"AAPL": 287.10})
    [pos] = open_positions(conn)
    assert (pos["account"], pos["symbol"], pos["style"], pos["shares"], pos["entry_price"]) == (
        "rules", "AAPL", "day", 348, 287.24,
    )
    assert (pos["stop"], pos["initial_stop"], pos["target"], pos["order_id"]) == (283.76, 283.76, 293.65, order_id)
    assert _cash(conn, "rules") == pytest.approx(40.48) and _cash(conn, "claude") == 100_000.0
    order = _row(conn, "orders", order_id)
    assert (order["status"], order["position_id"], order["closed_at"]) == ("filled", pos["id"], NOW.isoformat())
    log = _log(pos)
    assert [entry["step"] for entry in log] == [1, 2, 3, 4]
    titles = ["Why this trade", "Why this price", "Why this many shares", "Stops and targets"]
    assert [entry["title"] for entry in log] == titles
    assert all(entry["at"] == "2026-11-19T09:35:00-05:00" for entry in log)
    assert _lines(log, 1) == ["Day-trade plan, Down case"]
    assert _lines(log, 2) == [
        "trigger order at $286.95",
        "trigger = VWAP $286.95",
        "bar 6:35 AM PT, close $287.10",
        "trigger crossed; fill = max(trigger, bar close) = $287.10",
        "slippage +0.05% = $0.14 → $287.24",
    ]
    assert "chosen: 348 shares, limited by available cash" in _lines(log, 3)
    assert _lines(log, 4) == ["initial stop $283.76", "target $293.65"]
    assert live_orders(conn) == [] and open_symbols(conn) == {"AAPL"}


def test_position_is_not_exited_on_its_entry_bar(conn):
    _rules_order(conn)
    entry_bar = Bar(NOW, 287, 287.3, 283.0, 287.1)  # fills the trigger, and its low is under the stop
    process_fills(conn, NOW, {"AAPL": entry_bar}, {})
    process_fills(conn, et(9, 36), {"AAPL": entry_bar}, {})  # the next cycle sees the same bar again
    [pos] = open_positions(conn)
    assert pos["entry_price"] == 287.24
    later = et(9, 40)
    process_fills(conn, later, {"AAPL": Bar(later, 287, 287.3, 283.0, 287.1)}, {})  # the same dip on a later bar
    closed = _row(conn, "positions", pos["id"])
    assert (closed["status"], closed["exit_reason"], closed["exit_price"]) == ("closed", "stop", 283.62)


def test_exit_logs_the_result(conn):
    pos = _filled_aapl(conn)
    later = et(11, 0)
    process_fills(conn, later, {"AAPL": Bar(later, 293.20, 293.70, 293.00, 293.60)}, {"AAPL": 293.60})
    pos = _row(conn, "positions", pos["id"])
    assert (pos["status"], pos["exit_reason"], pos["exit_price"], pos["exit_at"]) == (
        "closed", "target", 293.50, later.isoformat(),
    )
    assert pos["pnl"] == pytest.approx(2178.48) and _cash(conn, "rules") == pytest.approx(102_178.48)
    log = _log(pos)
    assert [entry["step"] for entry in log] == [1, 2, 3, 4, 5] and log[-1]["title"] == "Why it closed"
    assert _lines(log, 5) == [
        "target $293.65",
        "bar 8:00 AM PT, close $293.60",
        "target hit; fill = max(target, bar close) = $293.65",
        "slippage −0.05% = $0.15 → $293.50",
        "P&L +$2,178.48 (+2.2%)",
        "+1.8R against the planned risk",
        "held 1h 25m",
    ]
    assert open_positions(conn) == [] and open_symbols(conn) == set()


def test_trend_position_stop_is_a_trend_stop(conn):
    _rules_order(conn, style="trend", target=None, expires="gtc")
    process_fills(conn, NOW, {"AAPL": BAR}, {})
    [pos] = open_positions(conn)
    assert _lines(_log(pos), 4) == ["initial stop $283.76", "no target"]
    later = et(10, 0)
    process_fills(conn, later, {"AAPL": Bar(later, 284.0, 284.5, 283.0, 283.5)}, {})
    pos = _row(conn, "positions", pos["id"])
    assert (pos["exit_reason"], pos["exit_price"]) == ("trend stop", 283.36)
    assert _lines(_log(pos), 5)[:2] == ["trend stop $283.76", "bar 7:00 AM PT, close $283.50"]


def test_loss_is_logged_with_a_minus_sign(conn):
    pos = _filled_aapl(conn)
    close_position(conn, pos["id"], 281.50, "end of day", ["end of day: sold on the 12:55 PM PT bar"], et(15, 56))
    lines = _lines(_log(_row(conn, "positions", pos["id"])), 5)
    assert lines == [
        "end of day: sold on the 12:55 PM PT bar",
        "P&L −$1,997.52 (−2.0%)",
        "−1.6R against the planned risk",
        "held 6h 21m",
    ]
    assert _cash(conn, "rules") == pytest.approx(40.48 + 348 * 281.50)
    with pytest.raises(ValueError):
        close_position(conn, pos["id"], 281.50, "end of day", [], et(15, 57))  # already closed
    with pytest.raises(ValueError):
        close_position(conn, pos["id"], 281.50, "bored", [], et(15, 57))


def test_held_time_over_a_day(conn):
    _rules_order(conn, style="trend", target=None, expires="gtc")
    process_fills(conn, NOW, {"AAPL": BAR}, {})
    [pos] = open_positions(conn)
    close_position(conn, pos["id"], 290.0, "trend stop", [], et(12, 40, day=21))
    assert _lines(_log(_row(conn, "positions", pos["id"])), 5)[-1] == "held 2d 3h"


def test_rejections_are_recorded(conn):
    _filled_aapl(conn)
    t = et(9, 40)
    again = _rules_order(conn, type="market", price=None, now=t)
    process_fills(conn, t, {"AAPL": Bar(t, 287.1, 287.5, 287.0, 287.4)}, {})
    row = _row(conn, "orders", again)
    assert (row["status"], row["status_reason"], row["closed_at"]) == ("rejected", "already held", t.isoformat())
    assert _log(row)[-1]["step"] == 6 and _log(row)[-1]["title"] == "Rejected"
    assert _lines(_log(row), 6)[:2] == ["already held", "bar 6:40 AM PT, close $287.40"]

    for symbol in ("BBB", "CCC"):
        _insert_position(conn, "rules", symbol, "day")
    t = et(9, 45)
    fourth = _rules_order(conn, symbol="DDD", type="market", price=None, now=t)
    no_cash = _rules_order(conn, symbol="EEE", style="trend", type="market", price=None, stop=90.0, target=None, now=t)
    process_fills(conn, t, {"DDD": Bar(t, 100, 101, 99, 100), "EEE": Bar(t, 100, 101, 99, 100)}, {})
    row = _row(conn, "orders", fourth)
    assert (row["status"], row["status_reason"]) == ("rejected", "3 day positions already open")
    row = _row(conn, "orders", no_cash)
    assert (row["status"], row["status_reason"]) == ("rejected", "no cash")
    assert "cash available: $40.48 → 0 shares" in _lines(_log(row), 6)
    assert {p["symbol"] for p in open_positions(conn)} == {"AAPL", "BBB", "CCC"}
    assert _cash(conn, "rules") == pytest.approx(40.48)


def test_bad_stop_and_zero_share_size_are_rejected(conn):
    t = et(9, 50)
    bad_stop = _place(conn, "claude", symbol="FFF", type="market", price=None, stop=105.0, now=t)
    zero = _place(conn, "claude", symbol="GGG", style="trend", type="market", price=None, stop=1.0, target=None, now=t)
    process_fills(conn, t, {"FFF": Bar(t, 100, 101, 99, 100), "GGG": Bar(t, 20_000, 20_010, 19_990, 20_000)}, {})
    assert _row(conn, "orders", bad_stop)["status_reason"] == "stop is not below the fill price"
    row = _row(conn, "orders", zero)  # risk per share $20,009 is more than the $15,000 budget; cash buys 4 shares
    assert (row["status"], row["status_reason"]) == ("rejected", "0-share size")
    assert open_positions(conn) == [] and _cash(conn, "claude") == 100_000.0


def test_a_buy_filling_at_or_above_its_target_is_rejected(conn):
    t = et(9, 50)
    above = _place(conn, "claude", symbol="HHH", type="market", price=None, stop=95.0, target=100.0, now=t)
    at = _place(conn, "claude", symbol="III", type="market", price=None, stop=95.0, target=100.05, now=t)
    below = _place(conn, "claude", symbol="JJJ", type="market", price=None, stop=95.0, target=100.06, now=t)
    bar = Bar(t, 100, 101, 99, 100)  # a market buy fills at $100.05 after slippage
    process_fills(conn, t, {"HHH": bar, "III": bar, "JJJ": bar}, {})
    for order_id in (above, at):
        row = _row(conn, "orders", order_id)
        assert (row["status"], row["status_reason"]) == ("rejected", "fill is at or above the target")
        assert _log(row)[-1]["step"] == 6 and _lines(_log(row), 6)[0] == "fill is at or above the target"
    assert _row(conn, "orders", below)["status"] == "filled"
    assert [p["symbol"] for p in open_positions(conn)] == ["JJJ"]


def test_ten_open_positions_block_a_new_one(conn):
    ensure_started(conn, NOW)
    for i in range(10):
        _insert_position(conn, "claude", f"T{i}", "trend")
    order = _place(conn, "claude", symbol="NEW", style="trend", type="market", price=None, stop=90.0, target=None)
    process_fills(conn, NOW, {"NEW": Bar(NOW, 100, 101, 99, 100)}, {})
    assert _row(conn, "orders", order)["status_reason"] == "10 positions already open"


def test_buy_now_cap_rejects_a_market_order_above_it(conn):
    buy_now = dict(style="trend", type="market", price=None, stop=90.0, target=None)
    over = _rules_order(conn, symbol="AAA", cap=100.0, **buy_now)
    within = _rules_order(conn, symbol="BBB", cap=101.0, **buy_now)
    bar = Bar(NOW, 100.0, 100.6, 99.9, 100.5)
    process_fills(conn, NOW, {"AAA": bar, "BBB": bar}, {})
    row = _row(conn, "orders", over)
    assert (row["status"], row["status_reason"]) == ("rejected", "above the buy-now cap")
    assert _lines(_log(row), 6)[1] == "bar 6:35 AM PT, close $100.50, above the buy-now cap $100.00"
    [pos] = open_positions(conn)
    assert (pos["symbol"], pos["entry_price"], pos["order_id"]) == ("BBB", 100.55, within)
    assert _lines(_log(pos), 2)[0] == "market order, up to $101.00"


def test_sell_order_closes_the_position(conn):
    pos = _filled_aapl(conn)
    sell = _rules_order(
        conn, side="sell", type="market", price=None, stop=None, target=None, why=["Claude: take profits"],
        where=["market order from Claude"], now=et(9, 40),
    )
    later = et(9, 45)
    process_fills(conn, later, {"AAPL": Bar(later, 288.0, 288.5, 287.5, 288.2)}, {})
    pos = _row(conn, "positions", pos["id"])
    assert (pos["status"], pos["exit_reason"], pos["exit_price"]) == ("closed", "sell order", 288.06)
    assert _lines(_log(pos), 5)[:5] == [
        "Claude: take profits",
        "market order",
        "market order from Claude",
        "bar 6:45 AM PT, close $288.20",
        "market order; fill = bar close = $288.20",
    ]
    order = _row(conn, "orders", sell)
    assert (order["status"], order["position_id"]) == ("filled", pos["id"])


def test_sell_order_waits_for_its_limit_and_skips_the_entry_bar(conn):
    _filled_aapl(conn)  # opened on the 9:35 bar
    sell = _rules_order(conn, side="sell", type="limit", price=290.0, stop=None, target=None, now=et(9, 36))
    rally = Bar(NOW, 286.9, 291.0, 286.8, 287.1)  # the same 9:35 bar, seen later, now reaching the limit
    process_fills(conn, et(9, 37), {"AAPL": rally}, {})
    assert _row(conn, "orders", sell)["status"] == "open" and len(open_positions(conn)) == 1
    later = et(9, 40)
    process_fills(conn, later, {"AAPL": Bar(later, 288.0, 289.9, 287.5, 289.5)}, {})
    assert _row(conn, "orders", sell)["status"] == "open"
    later = et(9, 45)
    process_fills(conn, later, {"AAPL": Bar(later, 289.5, 290.4, 289.0, 290.2)}, {})
    assert _row(conn, "orders", sell)["status"] == "filled" and open_positions(conn) == []


def test_sell_order_after_a_stop_out_is_cancelled(conn):
    _filled_aapl(conn)
    sell = _rules_order(conn, side="sell", type="limit", price=295.0, stop=None, target=None, now=et(9, 40))
    later = et(9, 45)
    process_fills(conn, later, {"AAPL": Bar(later, 284.0, 284.2, 283.0, 283.5)}, {})
    row = _row(conn, "orders", sell)
    assert (row["status"], row["status_reason"]) == ("cancelled", "no open position to sell")
    assert _log(row)[-1]["step"] == 6 and _log(row)[-1]["title"] == "Cancelled"


def test_close_above_orders_are_left_to_the_cycle(conn):
    order = _rules_order(conn, style="trend", type="close_above", price=286.0, target=None, expires="today")
    process_fills(conn, NOW, {"AAPL": BAR}, {})
    assert _row(conn, "orders", order)["status"] == "open" and open_positions(conn) == []


def test_fills_happen_only_in_the_regular_session(conn):
    _rules_order(conn)
    early = datetime(2026, 11, 19, 9, 25, tzinfo=ET)  # pre-market
    process_fills(conn, early, {"AAPL": Bar(early, 286.9, 287.3, 286.8, 287.1)}, {})
    friday = datetime(2026, 11, 27, 13, 5, tzinfo=ET)  # after an early close
    process_fills(conn, friday, {"AAPL": Bar(friday, 286.9, 287.3, 286.8, 287.1)}, {})
    assert open_positions(conn) == [] and len(live_orders(conn)) == 1


def test_bar_with_missing_prices_is_skipped_without_blocking_other_fills(conn):
    aapl = _filled_aapl(conn)  # the Rules account holds AAPL, stop $283.76
    _insert_position(conn, "claude", "MSFT", "trend")
    sell = _place(conn, "claude", symbol="MSFT", side="sell", type="market", price=None, stop=None, target=None,
                  now=et(9, 40))
    buy = _place(conn, "claude", symbol="NVDA", type="market", price=None, stop=90.0, now=et(9, 40))
    t, nan = et(9, 45), float("nan")
    bars = {
        "AAPL": Bar(t, 284.0, 284.2, 283.0, 283.5),  # a good bar under the stop
        "MSFT": Bar(t, 101.0, 101.5, 100.5, nan),  # Yahoo's NaN rows
        "NVDA": Bar(t, nan, nan, nan, nan),
    }
    process_fills(conn, t, bars, {"MSFT": nan})
    stopped = _row(conn, "positions", aapl["id"])
    assert (stopped["status"], stopped["exit_reason"], stopped["exit_price"]) == ("closed", "stop", 283.36)
    assert [p["symbol"] for p in open_positions(conn)] == ["MSFT"]
    assert (_row(conn, "orders", sell)["status"], _row(conn, "orders", buy)["status"]) == ("open", "open")
    assert _cash(conn, "claude") == 100_000.0


def test_close_position_refuses_a_fill_that_is_not_a_price(conn):
    pos = _filled_aapl(conn)
    for fill in (float("nan"), float("inf"), 0.0, None):
        with pytest.raises(ValueError):
            close_position(conn, pos["id"], fill, "end of day", ["end of day"], et(15, 56))
    [still] = open_positions(conn)
    assert still["id"] == pos["id"] and len(_log(still)) == 4 and _cash(conn, "rules") == pytest.approx(40.48)


def test_limit_buy_placed_mid_bar_is_judged_on_the_close(conn):
    placed = et(9, 37)  # two minutes into the 9:35 bar
    levels = dict(type="limit", price=100.0, stop=95.0, target=110.0, where=["limit = VWAP $100.00"], now=placed)
    xyz = _rules_order(conn, symbol="XYZ", **levels)
    abc = _place(conn, "claude", symbol="ABC", **levels)
    trg = _place(conn, "claude", symbol="TRG", **(levels | {"type": "trigger", "price": 101.0}))
    dip = Bar(NOW, 101.0, 101.5, 99.5, 100.5)  # its low and high came before the orders existed
    process_fills(conn, et(9, 38), {"XYZ": dip, "ABC": dip, "TRG": dip}, {})
    assert [o["id"] for o in live_orders(conn)] == [xyz, abc, trg] and open_positions(conn) == []

    # The same bar seen again, now closing under the limit: XYZ fills at that close.
    process_fills(conn, et(9, 39), {"XYZ": Bar(NOW, 101.0, 101.5, 99.5, 99.80)}, {})
    [pos] = open_positions(conn)
    assert (pos["symbol"], pos["entry_price"]) == ("XYZ", 99.85)
    assert _lines(_log(pos), 2) == [
        "limit order at $100.00",
        "limit = VWAP $100.00",
        "bar 6:35 AM PT, close $99.80",
        "bar started before the order; judged on its close only",
        "limit reached; fill = min(limit, bar close) = $99.80",
        "slippage +0.05% = $0.05 → $99.85",
    ]

    # From the next bar on, the normal rules: ABC fills on the 9:40 bar's low.
    t = et(9, 40)
    process_fills(conn, t, {"ABC": Bar(t, 101.0, 101.5, 99.5, 100.5)}, {})
    [pos] = open_positions(conn, "claude")
    assert (pos["symbol"], pos["entry_price"]) == ("ABC", 100.05)
    assert not any("judged on its close only" in line for line in _lines(_log(pos), 2))
    assert _row(conn, "orders", trg)["status"] == "open"


def test_stop_on_a_position_opened_mid_bar_is_judged_on_the_close(conn):
    _rules_order(conn)
    process_fills(conn, et(9, 41), {"AAPL": BAR}, {})  # Yahoo still shows the 9:35 bar at 9:41
    [pos] = open_positions(conn)
    assert (pos["entry_at"], pos["entry_bar_ts"]) == (et(9, 41).isoformat(), NOW.isoformat())
    started = et(9, 40)  # the next bar started a minute before the position opened
    process_fills(conn, et(9, 46), {"AAPL": Bar(started, 287.0, 287.2, 283.0, 284.0)}, {})  # dipped before 9:41
    assert len(open_positions(conn)) == 1
    process_fills(conn, et(9, 47), {"AAPL": Bar(started, 287.0, 287.2, 283.0, 283.5)}, {})  # now closes under the stop
    pos = _row(conn, "positions", pos["id"])
    assert (pos["status"], pos["exit_reason"], pos["exit_price"]) == ("closed", "stop", 283.36)
    assert _lines(_log(pos), 5)[:4] == [
        "stop $283.76",
        "bar 6:40 AM PT, close $283.50",
        "bar started before the position opened; judged on its close only",
        "stop hit; fill = min(stop, bar close) = $283.50",
    ]


def test_order_status_changes_log_their_step(conn):
    order = _rules_order(conn, style="trend", type="close_above", price=101.0, stop=95.0, target=None)
    set_order_status(conn, order, "armed", "closed at $102.00 above the trigger $101.00", et(16, 5), step=2)
    row = _row(conn, "orders", order)
    assert (row["status"], row["status_reason"], row["type"], row["closed_at"]) == (
        "armed", "closed at $102.00 above the trigger $101.00", "close_above", None,
    )
    assert [o["id"] for o in live_orders(conn)] == [order]
    nov20 = et(9, 35, day=20)
    set_order_status(conn, order, "open", "closed above the trigger at the last close", nov20, step=2, type="market")
    append_log(conn, order, 2, "a note", nov20)
    row = _row(conn, "orders", order)
    assert (row["status"], row["type"]) == ("open", "market")
    log = _log(row)
    assert [entry["step"] for entry in log] == [1, 2, 2, 2]
    assert _lines(log, 2) == [
        "closed at $102.00 above the trigger $101.00", "closed above the trigger at the last close", "a note",
    ]
    assert log[1]["at"] == "2026-11-19T16:05:00-05:00" and log[2]["title"] == "Why this price"
    set_order_status(conn, order, "cancelled", "cancelled: market is Risk-off", nov20)
    row = _row(conn, "orders", order)
    assert (row["status"], row["status_reason"], row["closed_at"]) == (
        "cancelled", "cancelled: market is Risk-off", nov20.isoformat(),
    )
    assert _log(row)[-1] == {
        "step": 6, "title": "Cancelled", "at": "2026-11-20T09:35:00-05:00", "lines": ["cancelled: market is Risk-off"],
    }
    assert live_orders(conn) == []
    with pytest.raises(ValueError):
        set_order_status(conn, order, "lost", "?", nov20)


def test_filled_status_adds_no_log_line(conn):
    order = _rules_order(conn)
    set_order_status(conn, order, "filled", "filled elsewhere", NOW)
    assert [entry["step"] for entry in _log(_row(conn, "orders", order))] == [1]


def test_record_rejected(conn):
    ensure_started(conn, NOW)
    entry = {"order": "limit", "price": "99", "stop": float("nan"), "target": 120, "expires": "gtc", "style": "trend"}
    order = record_rejected(
        conn, "claude", symbol="UPCO", reason="pullback", source="research 2026-11-19T06:10", now=NOW,
        why_not="invalid in Claude's orders file: price must be a positive number", entry=entry,
    )
    row = _row(conn, "orders", order)
    assert (row["status"], row["status_reason"], row["side"], row["style"], row["type"]) == (
        "rejected", "invalid in Claude's orders file: price must be a positive number", "buy", "trend", "limit",
    )
    assert (row["price"], row["stop"], row["target"], row["expires"], row["reason"]) == (
        None, None, 120.0, "gtc", "pullback",
    )
    assert _log(row) == [
        {"step": 6, "title": "Rejected", "at": NOW.isoformat(),
         "lines": ["invalid in Claude's orders file: price must be a positive number"]},
    ]
    bare = record_rejected(conn, "claude", symbol="?", reason="", source="research", why_not="not an object", now=NOW)
    assert (_row(conn, "orders", bare)["type"], _row(conn, "orders", bare)["style"]) == ("", "")
    assert live_orders(conn) == []


def test_raise_stop_never_lowers(conn):
    pos = _filled_aapl(conn)
    after_close = et(16, 5)
    assert raise_stop(conn, pos["id"], 283.0, "lower", after_close) is False
    assert raise_stop(conn, pos["id"], 283.76, "the same", after_close) is False
    [pos] = open_positions(conn)
    assert pos["stop"] == 283.76 and len(_log(pos)) == 4
    assert raise_stop(conn, pos["id"], 285.0, "2026-11-19: trailed to $285.00", after_close) is True
    [pos] = open_positions(conn)
    assert (pos["stop"], pos["initial_stop"]) == (285.0, 283.76)
    assert _log(pos)[-1] == {
        "step": 4, "title": "Stops and targets", "at": "2026-11-19T16:05:00-05:00",
        "lines": ["2026-11-19: trailed to $285.00"],
    }


def test_notes(conn):
    assert get_note(conn, "trend_done") is None
    set_note(conn, "trend_done", "2026-11-19")
    set_note(conn, "trend_done", "2026-11-20")
    assert get_note(conn, "trend_done") == "2026-11-20"


# --- Accounts, equity and the view ------------------------------------------------


def test_accounts_start_only_on_a_trading_day(conn):
    saturday = datetime(2026, 11, 21, 10, 0, tzinfo=ET)
    assert ensure_started(conn, saturday) is False
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0 and started_on(conn) is None
    assert ensure_started(conn, NOW) is True
    cash = {row["name"]: row["cash"] for row in conn.execute("SELECT * FROM accounts")}
    assert cash == {"rules": 100_000.0, "claude": 100_000.0} and set(cash) == set(ACCOUNTS)
    assert started_on(conn) == date(2026, 11, 19)
    assert ensure_started(conn, saturday) is True  # once they exist
    assert started_on(conn) == date(2026, 11, 19)


def test_account_view_stats(conn):
    ensure_started(conn, NOW)
    _insert_position(conn, "rules", "AAA", "day", pnl=300.0, exit_at=et(10, 0).isoformat())
    _insert_position(conn, "rules", "BBB", "day", pnl=-100.0, exit_at=et(11, 0).isoformat())
    _insert_position(conn, "rules", "CCC", "trend", pnl=200.0, exit_at=et(12, 0).isoformat())
    view = account_view(conn, "rules", {})
    assert view["stats"]["all"] == {"trades": 3, "win_rate": pytest.approx(2 / 3), "avg_win": 250, "avg_loss": -100}
    assert view["stats"]["day"]["trades"] == 2
    assert view["stats"]["trend"] == {"trades": 1, "win_rate": 1.0, "avg_win": 200, "avg_loss": None}
    assert [t["symbol"] for t in view["trades"]] == ["CCC", "BBB", "AAA"]  # newest first
    assert (view["name"], view["label"], view["started_on"]) == ("rules", "Rules", date(2026, 11, 19))
    empty = account_view(conn, "claude", {})["stats"]["all"]
    assert empty == {"trades": 0, "win_rate": None, "avg_win": None, "avg_loss": None}


def test_account_view_lists_positions_orders_and_rejections(conn):
    _filled_aapl(conn)
    live = _rules_order(conn, symbol="MSFT", type="limit", price=400.0, stop=390.0, target=420.0, now=et(9, 40))
    rejected = record_rejected(conn, "rules", symbol="XYZ", reason="", source="rules", why_not="no cash", now=et(9, 41))
    prices = {"AAPL": 290.0}
    assert equity_of(conn, "rules", prices) == pytest.approx(40.48 + 348 * 290.0)
    assert equity_of(conn, "rules", {}) == pytest.approx(100_000.0)  # no price: the entry price stands in
    view = account_view(conn, "rules", prices)
    assert view["cash"] == pytest.approx(40.48) and view["equity"] == pytest.approx(100_960.48)
    assert view["total_return"] == pytest.approx(0.0096048)
    [pos] = view["positions"]
    assert (pos["symbol"], pos["style"], pos["entry"], pos["price"], pos["stop"], pos["target"]) == (
        "AAPL", "day", 287.24, 290.0, 283.76, 293.65,
    )
    assert pos["pnl"] == pytest.approx(960.48) and pos["pnl_pct"] == pytest.approx(290.0 / 287.24 - 1)
    assert [entry["step"] for entry in pos["log"]] == [1, 2, 3, 4]
    assert [o["id"] for o in view["orders"]] == [live] and view["orders"][0]["log"][0]["step"] == 1
    assert [r["id"] for r in view["rejected"]] == [rejected] and view["rejected"][0]["log"][0]["step"] == 6
    assert view["trades"] == [] and view["vs_qqq"] is None and view["max_drawdown"] == 0.0


def test_account_view_says_whether_a_position_has_a_current_price(conn):
    _filled_aapl(conn)
    [priced] = account_view(conn, "rules", {"AAPL": 290.0})["positions"]
    [unpriced] = account_view(conn, "rules", {})["positions"]
    assert priced["priced"] is True and unpriced["priced"] is False
    assert unpriced["price"] == unpriced["entry"]  # the entry price still stands in for the totals


def test_account_view_before_the_accounts_start(conn):
    view = account_view(conn, "claude", {})
    assert (view["label"], view["started_on"], view["cash"], view["equity"], view["total_return"]) == (
        "Claude", None, 100_000.0, 100_000.0, 0.0,
    )
    assert view["positions"] == view["orders"] == view["trades"] == view["rejected"] == []


def test_max_drawdown_and_vs_qqq(conn):
    ensure_started(conn, NOW)
    rows = ((100_000, 500), (110_000, 505), (99_000, 510), (105_000, 520))
    for minute, (equity, qqq) in zip((35, 40, 45, 50), rows):
        conn.execute(
            "INSERT INTO equity (account, ts, equity, cash, qqq) VALUES ('rules', ?, ?, ?, ?)",
            (et(9, minute).isoformat(), equity, equity, qqq),
        )
    conn.execute("UPDATE accounts SET cash = 105000 WHERE name = 'rules'")  # live equity matches the last row
    conn.commit()
    view = account_view(conn, "rules", {"QQQ": 520.0})
    assert view["equity"] == 105_000 and view["total_return"] == pytest.approx(0.05)
    assert view["max_drawdown"] == pytest.approx(-0.10)
    assert view["vs_qqq"] == pytest.approx(0.05 - 0.04)  # QQQ 500 → 520 since the first row
    assert account_view(conn, "rules", {})["vs_qqq"] == pytest.approx(0.01)  # no live QQQ: the last row's stands in
    assert account_view(conn, "rules", {"QQQ": 525.0})["vs_qqq"] == pytest.approx(0.05 - 0.05)  # live QQQ wins


def test_record_equity_writes_one_row_per_account(conn):
    record_equity(conn, NOW, {"QQQ": 500.0})  # before the accounts exist: nothing
    assert conn.execute("SELECT COUNT(*) FROM equity").fetchone()[0] == 0
    _filled_aapl(conn)
    record_equity(conn, et(9, 40), {"AAPL": 290.0, "QQQ": 501.0})
    rows = {row["account"]: tuple(row)[1:] for row in conn.execute("SELECT * FROM equity")}
    assert rows["rules"] == ("2026-11-19T09:40:00-05:00", pytest.approx(100_960.48), pytest.approx(40.48), 501.0)
    assert rows["claude"] == ("2026-11-19T09:40:00-05:00", 100_000.0, 100_000.0, 501.0)


def test_equity_series_marks_gaps(conn):
    ensure_started(conn, NOW)
    times = [et(10, 0), et(10, 5), et(11, 30), et(15, 55), et(9, 35, day=20)]
    for t, qqq in zip(times, (500.0, 505.0, 510.0, 515.0, 520.0)):
        record_equity(conn, t, {"QQQ": qqq})
    series = equity_series(conn)
    assert [p["t"] for p in series] == [t.isoformat() for t in times]
    # 11:30 and 15:55 each follow missed regular-session time (85 and 265 minutes): gaps.
    # 15:55 → 9:35 the next morning misses only 10 regular minutes (the last bar and the first): not a gap.
    assert [p["gap_before"] for p in series] == [False, False, True, True, False]
    assert series[0]["qqq"] == 100_000 and series[-1]["qqq"] == pytest.approx(104_000)
    assert series[0]["rules"] == series[0]["claude"] == 100_000.0
    assert set(series[0]) == {"t", "rules", "claude", "qqq", "gap_before"}


def _points(*rows):
    """An equity_series-shaped list: (ET datetime, rules equity) pairs, Claude's left out."""
    return [{"t": t.isoformat(), "rules": value, "claude": None, "qqq": None, "gap_before": False} for t, value in rows]


START = (datetime(2026, 11, 19, 16, 0, tzinfo=ET), 100_000.0)  # start_at_close's opening point


def test_day_change_on_a_normal_day():
    series = _points(START, (et(9, 35, day=20), 100_400.0), (et(10, 0, day=20), 100_900.0))
    change = day_change(series, "rules", 101_240.15, et(10, 3, day=20))
    assert change["change"] == pytest.approx(1_240.15) and change["pct"] == pytest.approx(0.0124015)
    assert change["session"] == date(2026, 11, 20) and change["is_today"] and change["label"] == "today"
    # The base is the last point at or before the previous close, not the first one that day.
    series = _points((et(9, 35), 100_000.0), (et(15, 55), 99_000.0), (et(17, 0), 98_000.0), (et(9, 35, day=20), 99_500.0))
    assert day_change(series, "rules", 99_300.0, et(9, 40, day=20))["change"] == pytest.approx(300.0)
    assert day_change(series, "claude", 99_300.0, et(9, 40, day=20))["change"] is None  # no points of its own


def test_day_change_on_the_start_day():
    # The day after the start: measured from the start point at the 11-19 close.
    series = _points(START, (et(9, 35, day=20), 99_690.0))
    change = day_change(series, "rules", 99_690.0, et(9, 35, day=20))
    assert change["change"] == pytest.approx(-310.0) and change["pct"] == pytest.approx(-0.0031)
    # The start day itself has no previous close of its own: the start point stands in.
    change = day_change(_points(START), "rules", 100_000.0, et(17, 30))
    assert change["change"] == 0.0 and change["is_today"] and change["session"] == date(2026, 11, 19)


def test_day_change_on_a_weekend_and_before_the_first_cycle():
    series = _points(
        START, (et(9, 35, day=20), 100_400.0), (et(15, 55, day=20), 101_500.0), (et(18, 0, day=20), 101_800.0)
    )
    for now in (et(12, 0, day=21), et(6, 0, day=23), et(9, 31, day=23)):  # Saturday; Monday pre-market and open
        change = day_change(series, "rules", 101_800.0, now)
        assert change["change"] == pytest.approx(1_500.0), now  # Friday's close, not the after-hours point
        assert change["session"] == date(2026, 11, 20) and not change["is_today"] and change["label"] == "Fri"
    # Early close (Fri 11-27 ends at 1:00 PM ET): the 12:55 point is the base, not the 1:30 one.
    series = _points((datetime(2026, 11, 27, 12, 55, tzinfo=ET), 102_000.0),
                     (datetime(2026, 11, 27, 13, 30, tzinfo=ET), 103_000.0),
                     (datetime(2026, 11, 30, 9, 35, tzinfo=ET), 102_500.0))
    assert day_change(series, "rules", 102_600.0, datetime(2026, 11, 30, 9, 40, tzinfo=ET))["change"] == pytest.approx(600.0)


def test_day_change_without_enough_history_is_none():
    empty = day_change([], "rules", 100_000.0, et(10, 0, day=20))
    assert empty["change"] is None and empty["pct"] is None and empty["label"] == "Thu"  # no cycle today yet
    # A gap: nothing between the 11-19 start and Tuesday 11-24, so there is no Monday close to measure from.
    series = _points(START, (et(10, 0, day=24), 101_000.0))
    change = day_change(series, "rules", 101_000.0, et(10, 5, day=24))
    assert change["change"] is None and change["pct"] is None and change["is_today"]
    # A weekend after a Friday with no data: no Friday close either.
    change = day_change(_points(START), "rules", 100_000.0, et(12, 0, day=21))
    assert change["change"] is None and change["label"] == "Fri"


def test_connect_readonly_missing_file_is_none(tmp_path):
    assert connect_readonly(tmp_path / "none.db") is None
    assert not (tmp_path / "none.db").exists()
    writer = connect(tmp_path / "a.db")
    reader = None
    try:
        ensure_started(writer, NOW)
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        reader = connect_readonly(tmp_path / "a.db")
        assert reader.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 2
        assert started_on(reader) == date(2026, 11, 19)
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("DELETE FROM accounts")
    finally:
        writer.close()
        if reader is not None:
            reader.close()


def test_connect_defaults_to_the_data_folder(home):
    connection = connect()
    try:
        assert (home / "data" / DB_FILE).exists()
    finally:
        connection.close()


# --- Dip trades (A21) -----------------------------------------------------------


def test_half_size_risk_budget():
    s = size_position(100_000, 100_000, 100, 80, risk_fraction=0.075)
    assert (s.risk_shares, s.shares, s.binding, s.risk_fraction) == (375, 375, "risk", 0.075)
    assert sizing_lines(s, 100, 80)[1] == "risk budget: 7.5% = $7,500.00"
    assert size_position(100_000, 100_000, 100, 80).shares == 750  # the shared 15%
    assert size_position(100_000, 100_000, 100, 80).risk_fraction == 0.15


def test_place_order_rejects_a_bad_risk_fraction(conn):
    for bad in (0, 0.2, -0.05, float("nan")):
        with pytest.raises(ValueError):
            _rules_order(conn, style="dip", risk_fraction=bad)
    shared = _rules_order(conn, style="dip")
    half = _rules_order(conn, style="dip", risk_fraction=0.075)
    assert _row(conn, "orders", shared)["risk_fraction"] is None
    assert _row(conn, "orders", half)["risk_fraction"] == 0.075


TASK_6_ORDERS = """
CREATE TABLE orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
    style TEXT NOT NULL DEFAULT '', type TEXT NOT NULL DEFAULT '', price REAL, stop REAL, target REAL, cap REAL,
    expires TEXT NOT NULL DEFAULT '', session_date TEXT, status TEXT NOT NULL, status_reason TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, closed_at TEXT,
    position_id INTEGER, where_lines TEXT NOT NULL DEFAULT '[]', log TEXT NOT NULL DEFAULT '[]'
);
INSERT INTO orders (account, symbol, side, status, created_at) VALUES ('rules', 'OLD', 'buy', 'expired', 'then');
"""


def test_old_database_gains_the_risk_fraction_and_levels_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(TASK_6_ORDERS)
    old.close()
    upgraded = connect(path)
    try:
        columns = [row["name"] for row in upgraded.execute("PRAGMA table_info(orders)")]
        assert columns[-6:] == ["risk_fraction", "levels_lines", "in_play", "heat_cap", "position_cap", "ladder"]
        assert upgraded.execute("SELECT in_play FROM orders WHERE symbol = 'OLD'").fetchone()[0] is None
        assert upgraded.execute("SELECT heat_cap FROM orders WHERE symbol = 'OLD'").fetchone()[0] is None
        assert upgraded.execute("SELECT levels_lines FROM orders WHERE symbol = 'OLD'").fetchone()[0] == "[]"
        assert upgraded.execute("SELECT risk_fraction FROM orders WHERE symbol = 'OLD'").fetchone()[0] is None
        _place(upgraded, "rules", style="dip", risk_fraction=0.075)
    finally:
        upgraded.close()
    again = connect(path)  # the column is added once
    again.close()


def test_dip_order_is_sized_on_its_own_risk_fraction(conn):
    _rules_order(conn, style="dip", risk_fraction=0.075, stop=200.0)
    process_fills(conn, NOW, {"AAPL": BAR}, {})
    [pos] = open_positions(conn)
    lines = _lines(_log(pos), 3)
    assert lines[1] == "risk budget: 7.5% = $7,500.00"
    assert lines[2].endswith("→ the risk limit allows 85 shares")
    assert pos["shares"] == 85 and pos["style"] == "dip"


def test_dip_stats_and_stop_reason(conn):
    _rules_order(conn, style="dip", risk_fraction=0.075)
    process_fills(conn, NOW, {"AAPL": BAR}, {})
    [pos] = open_positions(conn)
    later = et(10, 0)
    process_fills(conn, later, {"AAPL": Bar(later, 284.0, 284.5, 283.0, 283.5)}, {})
    pos = _row(conn, "positions", pos["id"])
    assert (pos["status"], pos["exit_reason"]) == ("closed", "stop")
    stats = account_view(conn, "rules", {})["stats"]
    assert stats["dip"]["trades"] == 1 and stats["day"]["trades"] == 0 and stats["all"]["trades"] == 1


def test_step_4_says_where_the_stop_and_target_came_from(conn):
    sources = ["VWAP $286.95 − 0.3 × ATR $10.63", "the session high, the nearest level above the entry"]
    _rules_order(conn, levels=sources)
    _place(conn, "claude", symbol="MSFT", style="trend", type="market", price=None, stop=280.0, target=None,
           levels=["Claude's stop"])
    process_fills(conn, NOW, {"AAPL": BAR, "MSFT": BAR}, {})
    aapl, msft = open_positions(conn)
    assert _lines(_log(aapl), 4) == [
        "initial stop $283.76 = VWAP $286.95 − 0.3 × ATR $10.63",
        "target $293.65 = the session high, the nearest level above the entry",
    ]
    assert _lines(_log(msft), 4) == ["initial stop $280.00 = Claude's stop", "no target"]


# --- Portfolio heat ---------------------------------------------------------------


def _open_position(conn, account, symbol, *, shares, entry, stop):
    conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, entry_bar_ts, stop, "
        "initial_stop, status) VALUES (?, ?, 'trend', ?, ?, ?, ?, ?, ?, 'open')",
        (account, symbol, shares, entry, NOW.isoformat(), NOW.isoformat(), stop, stop),
    )
    conn.execute("UPDATE accounts SET cash = cash - ? WHERE name = ?", (shares * entry, account))
    conn.commit()


def test_heat_is_open_risk_plus_pending_buys_over_equity(conn):
    ensure_started(conn, NOW)
    _open_position(conn, "rules", "MSFT", shares=100, entry=100.0, stop=90.0)  # $1,000 at risk
    _open_position(conn, "rules", "NVDA", shares=10, entry=100.0, stop=105.0)  # a stop above the entry risks nothing
    # a pending trigger at $200, stop $190: 15% of $100,000 allows 1,500 shares, the cash ($89,000) 445 → $4,450
    _rules_order(conn, symbol="AMD", price=200.0, stop=190.0, target=None)
    heat = portfolio_heat(conn, "rules", {})
    assert heat["open"] == pytest.approx(1_000.0) and heat["pending"] == pytest.approx(4_450.0)
    assert heat["equity"] == pytest.approx(100_000.0) and heat["fraction"] == pytest.approx(0.0545)
    assert heat["cap"] == pytest.approx(30_000.0) and heat["room"] == pytest.approx(30_000.0 - 5_450.0)


def test_pending_buys_share_the_cash_oldest_first(conn):
    ensure_started(conn, NOW)
    _rules_order(conn, symbol="AAA", price=100.0, stop=90.0, target=None)  # all the cash: 1,000 shares, $10,000
    _rules_order(conn, symbol="BBB", price=100.0, stop=90.0, target=None)  # no cash left: nothing pending
    assert portfolio_heat(conn, "rules", {})["pending"] == pytest.approx(10_000.0)


def test_a_fill_under_the_heat_cap_is_sized_down_to_fit(conn):
    ensure_started(conn, NOW)
    _open_position(conn, "rules", "WIDE", shares=300, entry=100.0, stop=20.0)  # $24,000 at risk: $6,000 room
    _rules_order(conn, symbol="MSFT", heat_cap=0.30, price=100.0, stop=90.0, target=None)
    process_fills(conn, NOW, {"MSFT": Bar(NOW, 100.0, 100.0, 100.0, 100.0)}, {})
    [msft] = [p for p in open_positions(conn) if p["symbol"] == "MSFT"]
    lines = _lines(_log(msft), 3)
    # fill $100.05: the risk allows 1,492 shares, the cash 699, the heat cap $6,000 ÷ $10.05 = 597
    assert msft["shares"] == 597
    assert ("portfolio heat cap: 30% of equity = $30,000.00, less $24,000.00 open and pending risk = $6,000.00 "
            "room → 597 shares") in lines
    assert lines[-2] == "chosen: 597 shares, limited by the portfolio heat cap"


def test_a_buy_with_too_little_room_under_the_heat_cap_is_rejected(conn):
    ensure_started(conn, NOW)
    _open_position(conn, "rules", "WIDE", shares=330, entry=100.0, stop=10.0)  # $29,700 at risk: $300 room
    order = _rules_order(conn, heat_cap=0.30, stop=280.0)  # 41 shares fit of the 233 the cash allows
    process_fills(conn, NOW, {"AAPL": BAR}, {})
    row = _row(conn, "orders", order)
    assert row["status"] == "rejected"
    assert row["status_reason"].startswith("portfolio heat 29.7% of equity leaves $300.00 of risk under the 30% cap")
    assert "under the 25% a buy needs" in row["status_reason"]


def test_an_order_without_a_heat_cap_ignores_the_heat(conn):
    ensure_started(conn, NOW)
    _open_position(conn, "rules", "WIDE", shares=330, entry=100.0, stop=10.0)
    _rules_order(conn, stop=280.0)
    process_fills(conn, NOW, {"AAPL": BAR}, {})
    [aapl] = [p for p in open_positions(conn) if p["symbol"] == "AAPL"]
    assert aapl["shares"] == 233 and not any("heat" in line for line in _lines(_log(aapl), 3))


def test_heat_skip_before_placing(conn):
    ensure_started(conn, NOW)
    assert heat_skip(conn, "rules", {}, price=100.0, stop=90.0, risk_fraction=0.15) is None
    _open_position(conn, "rules", "WIDE", shares=330, entry=100.0, stop=10.0)
    why = heat_skip(conn, "rules", {}, price=100.0, stop=90.0, risk_fraction=0.15)
    assert why is not None and "room for 30 shares of 670" in why


def test_the_account_view_carries_the_heat(conn):
    ensure_started(conn, NOW)
    _open_position(conn, "rules", "MSFT", shares=100, entry=100.0, stop=90.0)
    heat = account_view(conn, "rules", {"MSFT": 100.0})["heat"]
    assert heat["fraction"] == pytest.approx(0.01) and heat["cap_fraction"] == 0.30


# --- Discount tranches ------------------------------------------------------------------------


def _tranche(conn, n=1, **over):
    ladder = {"levels": [80.0, 70.0, 60.0], "stop": 51.25, "target": 84.17, "tranche": n}
    order = dict(symbol="DISC", style="discount", type="limit", price=[80.0, 70.0, 60.0][n - 1], stop=51.25,
                 target=84.17, position_cap=0.25 / 3, ladder=ladder, why=["Discount ladder"], where=["limit"])
    return _rules_order(conn, **(order | over))


def test_discount_tranches_add_to_a_held_name_under_their_own_cap(conn):
    first = _tranche(conn, 1)
    process_fills(conn, NOW, {"DISC": Bar(NOW, 80.0, 80.5, 79.5, 79.8)}, {"DISC": 79.8})
    [pos] = open_positions(conn)
    assert pos["style"] == "discount" and pos["shares"] == 104  # $8,333 cap / $79.84
    assert json.loads(_row(conn, "orders", first)["ladder"])["tranche"] == 1
    _tranche(conn, 2)
    later = et(10, 0)
    process_fills(conn, later, {"DISC": Bar(later, 70.5, 70.6, 69.5, 69.9)}, {"DISC": 69.9})
    assert sorted(p["shares"] for p in open_positions(conn)) == [104, 117]  # two tranches of the one name


def test_a_non_discount_buy_still_cannot_add_to_a_held_name(conn):
    _tranche(conn, 1)
    process_fills(conn, NOW, {"DISC": Bar(NOW, 80.0, 80.5, 79.5, 79.8)}, {"DISC": 79.8})
    order = _rules_order(conn, symbol="DISC", style="trend", type="market", price=None, stop=70.0, target=None)
    later = et(10, 0)
    process_fills(conn, later, {"DISC": Bar(later, 80.0, 80.5, 79.5, 79.8)}, {"DISC": 79.8})
    assert _row(conn, "orders", order)["status_reason"] == "already held"


def test_tranches_of_one_name_count_once_against_the_most_positions(conn):
    for i in range(9):
        _insert_position(conn, "rules", f"S{i}", "trend")
    _tranche(conn, 1)
    process_fills(conn, NOW, {"DISC": Bar(NOW, 80.0, 80.5, 79.5, 79.8)}, {"DISC": 79.8})
    _tranche(conn, 2)
    later = et(10, 0)
    process_fills(conn, later, {"DISC": Bar(later, 70.5, 70.6, 69.5, 69.9)}, {"DISC": 69.9})
    assert len(open_positions(conn)) == 11  # ten names


def test_a_discount_target_sells_part_and_the_rest_trails_from_the_entry(conn):
    _tranche(conn, 1)
    process_fills(conn, NOW, {"DISC": Bar(NOW, 80.0, 80.5, 79.5, 79.8)}, {"DISC": 79.8})
    [pos] = open_positions(conn)
    later = et(11, 0)
    process_fills(conn, later, {"DISC": Bar(later, 84.0, 84.5, 83.9, 84.3)}, {"DISC": 84.3})
    [rest] = open_positions(conn)
    assert rest["id"] == pos["id"] and rest["shares"] == 52 and rest["target"] is None
    assert rest["stop"] == pytest.approx(79.84)  # raised to the entry
    sold = conn.execute("SELECT * FROM positions WHERE status = 'closed'").fetchone()
    assert (sold["shares"], sold["exit_reason"], sold["exit_price"]) == (52, "part sale", 84.26)
    assert sold["pnl"] == pytest.approx(52 * (84.26 - 79.84))
    assert _lines(_log(sold), 5)[0] == "target $84.17: sell 50% of the tranche"
    assert "sold 52 shares at $84.26" in _lines(_log(rest), 4)[-1]
    # no more tranches once the part is sold
    assert adds_tranche({"style": "discount"}, [rest]) is False
    assert adds_tranche({"style": "discount"}, [pos]) is True and adds_tranche({"style": "trend"}, [pos]) is False


def test_a_one_share_tranche_sells_whole_at_its_target(conn):
    _tranche(conn, 1, position_cap=0.0009)
    process_fills(conn, NOW, {"DISC": Bar(NOW, 80.0, 80.5, 79.5, 79.8)}, {"DISC": 79.8})
    later = et(11, 0)
    process_fills(conn, later, {"DISC": Bar(later, 84.0, 84.5, 83.9, 84.3)}, {"DISC": 84.3})
    assert open_positions(conn) == []
    assert conn.execute("SELECT exit_reason FROM positions").fetchone()[0] == "part sale"
