"""Claude's orders (A11): validating the research run's file, handing it over, and applying it in the loop."""

import json
import time
from dataclasses import asdict
from datetime import date, datetime

import pytest

from tracker.accounts import Bar, connect, ensure_started, live_orders, open_positions, place_order, process_fills
from tracker.config import Ticker
from tracker.market import ET, PT
from tracker import orders
from tracker.orders import (
    APPLYING_FILE,
    BAD_FILE,
    PENDING_FILE,
    apply_pending,
    orders_session_date,
    parse_orders_text,
    validate_orders,
    write_pending,
)
from tracker.plans import dip_plan, trend_plan

TODAY = date(2026, 11, 19)  # a Thursday
MODEL = "claude-opus-5-5"
TICKERS = {
    "UPCO": Ticker("UPCO", "Upco Industries", "stock", "Upco", ("Upco",)),
    "LEVX": Ticker("LEVX", "Levx Ultra Silver", "leveraged", "silver price", ("silver",), "2× silver"),
}
HELD = {"DOWNCO": 90.0}
PRICES = {"UPCO": 100.0, "LEVX": 50.0, "DOWNCO": 100.0}
GOOD = [
    {"symbol": "UPCO", "action": "buy", "style": "trend", "order": "limit", "price": 99, "stop": 95, "target": 110,
     "expires": "gtc", "reason": "pullback"},
    {"symbol": "DOWNCO", "action": "sell", "order": "market", "reason": "thesis broken"},
    {"symbol": "DOWNCO", "action": "update_stop", "stop": 95, "reason": "lock in"},
]


def pt(h, m, day=19):
    """An aware time in PT on 2026-11-`day`."""
    return datetime(2026, 11, day, h, m, tzinfo=PT)


RUN = pt(6, 10)  # when the research run started
SOURCE = "research 2026-11-19T09:10:00-05:00"


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "accounts.db")
    yield connection
    connection.close()


def validate(raw, held=HELD):
    return validate_orders(raw, tickers=TICKERS, held=held, prices=PRICES)


def reasons(dropped):
    return [d["reason"] for d in dropped]


# --- Validation -------------------------------------------------------------------


def test_validate_orders_accepts_a_buy_a_sell_and_a_stop_update():
    valid, dropped = validate(GOOD)
    assert dropped == []
    assert valid == [
        {"symbol": "UPCO", "action": "buy", "side": "long", "style": "trend", "order": "limit", "price": 99.0, "stop": 95.0,
         "target": 110.0, "expires": "gtc", "reason": "pullback"},
        {"symbol": "DOWNCO", "action": "sell", "side": "long", "style": None, "order": "market", "price": None, "stop": None,
         "target": None, "expires": "gtc", "reason": "thesis broken"},
        {"symbol": "DOWNCO", "action": "update_stop", "stop": 95.0, "reason": "lock in"},
    ]


@pytest.mark.parametrize("change, reason", [
    ({"symbol": "NOPE"}, "unknown symbol"),
    ({"action": "short"}, "action must be buy, sell, cover or update_stop"),
    ({"stop": None}, "stop is required for a buy"),
    ({"stop": 99.5}, "stop must be below the entry"),
    ({"price": "99"}, "price must be a positive number"),
    ({"price": float("nan")}, "price must be a positive number"),
    ({"order": "limit", "price": None}, "price is required for a limit or trigger order"),
    ({"target": 98}, "target must be above the entry"),
    ({"expires": "friday"}, "expires must be today or gtc"),
    ({"symbol": "LEVX", "price": 49, "stop": 48, "target": 55}, "leveraged funds are day trades only"),
    ({"symbol": "DOWNCO"}, "already held"),
])
def test_validate_orders_drops_bad_entries_with_reasons(change, reason):
    entry = GOOD[0] | change
    valid, dropped = validate([entry])
    assert valid == []
    assert reasons(dropped) == [reason]
    assert dropped[0]["entry"]["symbol"] == entry["symbol"]
    json.dumps(dropped, allow_nan=False)  # strict JSON: a NaN as written is kept as text


def test_more_validation_reasons():
    cases = [
        (GOOD[0] | {"stop": -5}, "stop must be a positive number"),
        (GOOD[0] | {"target": True}, "target must be a positive number"),
        (GOOD[0] | {"style": "swing"}, "style must be day, trend or dip"),
        (GOOD[0] | {"order": "close_above"}, "order must be market, limit or trigger"),
        (GOOD[0] | {"order": "market", "price": None, "stop": 100}, "stop must be below the entry"),  # latest $100
        (GOOD[0] | {"order": "market", "price": None, "target": 100}, "target must be above the entry"),
        (GOOD[0] | {"expires": None}, "expires must be today or gtc"),
    ]
    for entry, reason in cases:
        assert reasons(validate([entry])[1]) == [reason], entry


def test_update_stop_must_move_up_and_stay_below_the_price():
    for stop, reason in ((90, "a stop can only move up"), (100, "stop must be below the current price")):
        valid, dropped = validate([GOOD[2] | {"stop": stop}])
        assert valid == [] and reasons(dropped) == [reason]
    assert reasons(validate([GOOD[2] | {"symbol": "UPCO"}])[1]) == ["no open position"]
    assert reasons(validate([GOOD[2] | {"stop": None}])[1]) == ["stop must be a positive number"]


def test_sell_needs_a_position():
    valid, dropped = validate([GOOD[1] | {"symbol": "UPCO"}])
    assert valid == [] and reasons(dropped) == ["no open position to sell"]
    assert reasons(validate([GOOD[1] | {"order": "trigger", "price": 105}])[1]) == ["a sell must be market or limit"]
    assert reasons(validate([GOOD[1] | {"order": "limit"}])[1]) == ["price is required for a limit or trigger order"]
    [limit], _ = validate([GOOD[1] | {"order": "limit", "price": 105, "expires": "today"}])
    assert (limit["order"], limit["price"], limit["expires"]) == ("limit", 105.0, "today")


def test_duplicate_buy_keeps_the_first():
    second = GOOD[0] | {"price": 98, "reason": "second"}
    valid, dropped = validate([GOOD[0], second])
    assert [v["reason"] for v in valid] == ["pullback"]
    assert reasons(dropped) == ["duplicate buy"]
    # only a valid buy counts: a dropped one doesn't block the next
    valid, dropped = validate([GOOD[0] | {"stop": 99.5}, GOOD[0]])
    assert len(valid) == 1 and reasons(dropped) == ["stop must be below the entry"]


def test_validate_orders_survives_garbage():
    raw = [None, 7, "buy AAPL", [], {}, {"symbol": ["UPCO"]}, {"symbol": "UPCO", "action": "buy", "reason": "x" * 5000}]
    raw += [dict(GOOD[0])] * 5000
    valid, dropped = validate_orders(raw, tickers=TICKERS, held={}, prices=PRICES)
    assert len(valid) == 1 and len(valid) + len(dropped) == len(raw)
    assert sum(d["reason"] == "too many entries (limit 50)" for d in dropped) == len(raw) - 50
    assert all(len(json.dumps(d["entry"], default=str)) < 1000 for d in dropped)
    assert reasons(dropped[:7]) == [
        "not an object", "not an object", "not an object", "not an object",
        "unknown symbol", "unknown symbol", "style must be day, trend or dip",
    ]
    assert reasons(dropped[7:49]) == ["duplicate buy"] * 42


def test_long_reason_is_cut_to_300_characters():
    [entry], _ = validate([GOOD[0] | {"reason": "y" * 301}])
    assert entry["reason"] == "y" * 300
    [entry], _ = validate([GOOD[0] | {"reason": {"text": "not a string"}}])
    assert entry["reason"] == ""
    _, [dropped] = validate([GOOD[0] | {"symbol": "NOPE", "reason": "z" * 5000}])
    assert dropped["entry"]["reason"] == "z" * 300


def test_day_buy_always_expires_today():
    [entry], dropped = validate([GOOD[0] | {"style": "day", "expires": "gtc"}])
    assert dropped == [] and (entry["style"], entry["expires"]) == ("day", "today")


def test_claude_may_buy_a_dip():
    dip = {"symbol": "UPCO", "action": "buy", "style": "dip", "order": "trigger", "price": 101, "stop": 95,
           "target": 110, "expires": "today", "reason": "r"}
    [entry], dropped = validate([dip])
    assert dropped == [] and (entry["style"], entry["order"], entry["expires"]) == ("dip", "trigger", "today")
    [entry], _ = validate([dip | {"expires": "gtc"}])
    assert entry["expires"] == "gtc"  # a dip buy keeps Claude's expiry
    levx = dip | {"symbol": "LEVX", "price": 49, "stop": 48, "target": 55}
    assert reasons(validate([levx])[1]) == ["leveraged funds are day trades only"]
    assert reasons(validate([dip | {"style": "swing"}])[1]) == ["style must be day, trend or dip"]


def test_parse_orders_text():
    assert parse_orders_text("[]") == []
    assert parse_orders_text('[{"symbol": "UPCO"}]') == [{"symbol": "UPCO"}]
    assert parse_orders_text('{"a": 1}') is None
    assert parse_orders_text("not json") is None
    assert parse_orders_text("") is None
    assert parse_orders_text("[" * 100_000) is None  # nested too deep to parse


def test_orders_session_date():
    assert orders_session_date(pt(6, 10)) == date(2026, 11, 19)  # Thursday morning
    assert orders_session_date(pt(14, 0)) == date(2026, 11, 20)  # Thursday after the close
    assert orders_session_date(pt(9, 0, 21)) == date(2026, 11, 23)  # Saturday
    assert orders_session_date(pt(14, 0, 25)) == date(2026, 11, 27)  # skips Thanksgiving
    assert orders_session_date(pt(10, 30, 27)) == date(2026, 11, 30)  # after Nov 27's early close


# --- The hand-over file -------------------------------------------------------------


def buy(symbol="UPCO", **over):
    """A buy as validate_orders normalises it."""
    return {"symbol": symbol, "action": "buy", "style": "trend", "order": "limit", "price": 99.0, "stop": 95.0,
            "target": None, "expires": "gtc", "reason": "pullback"} | over


def sell(symbol="DOWNCO", **over):
    return {"symbol": symbol, "action": "sell", "style": None, "order": "market", "price": None, "stop": None,
            "target": None, "expires": "gtc", "reason": "thesis broken"} | over


def update_stop(symbol="DOWNCO", stop=95.0, reason="lock in"):
    return {"symbol": symbol, "action": "update_stop", "stop": stop, "reason": reason}


def pending(data_dir, valid=(), dropped=(), *, session=TODAY, plans=None):
    write_pending(data_dir, valid=list(valid), dropped=list(dropped), started_at=RUN, model=MODEL,
                  session_date=session, plans=plans or {"trend": {}, "day": {}})


def test_write_pending_keeps_the_plans_for_the_valid_symbols(tmp_path):
    trend = {"UPCO": {"line": "upco trend"}, "NEWCO": {"line": "newco trend"}}
    day = {"UPCO": {"line": "upco day"}, "LEVX": {"line": "levx day"}}
    dropped = [{"entry": 7, "reason": "not an object"}]
    pending(tmp_path, [buy("UPCO"), update_stop("DOWNCO")], dropped, plans={"trend": trend, "day": day})
    assert json.loads((tmp_path / PENDING_FILE).read_text(encoding="utf-8")) == {
        "started_at": "2026-11-19T09:10:00-05:00",
        "model": MODEL,
        "session_date": "2026-11-19",
        "valid": [buy("UPCO"), update_stop("DOWNCO")],
        "dropped": dropped,
        "plans": {"trend": {"UPCO": {"line": "upco trend"}}, "day": {"UPCO": {"line": "upco day"}}, "dip": {}},
    }


# --- Applying it ------------------------------------------------------------------------


def hold(conn, symbol="DOWNCO", *, stop=90.0, style="trend", account="claude"):
    """An open position written straight to the table (the accounts are started first)."""
    ensure_started(conn, pt(6, 0))
    stamp = pt(7, 0, 18).astimezone(ET).isoformat()
    cursor = conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, entry_bar_ts, stop, "
        "initial_stop, status) VALUES (?, ?, ?, 10, 100.0, ?, ?, ?, ?, 'open')",
        (account, symbol, style, stamp, stamp, stop, stop),
    )
    conn.commit()
    return cursor.lastrowid


def live_order(conn, symbol="NEWCO", *, account="claude", side="buy"):
    ensure_started(conn, pt(6, 0))
    return place_order(
        conn, account, symbol=symbol, side=side, style="trend", type="limit", price=80.0,
        stop=75.0 if side == "buy" else None, target=None, expires="gtc", session_date=date(2026, 11, 18),
        reason="earlier", source="earlier", why=[], where=[], now=pt(6, 0),
    )


def _order(conn, order_id):
    return conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


def _claude_orders(conn):
    return conn.execute("SELECT * FROM orders WHERE account = 'claude' ORDER BY id").fetchall()


def _lines(row, step):
    """Every line a row's decision log holds under one step, in order."""
    return [line for entry in json.loads(row["log"]) if entry["step"] == step for line in entry["lines"]]


def apply(conn, data_dir, now=pt(6, 15), prices=PRICES):
    return apply_pending(conn, data_dir, now, prices)


def test_apply_replaces_all_unfilled_orders(conn, tmp_path):
    position_id = hold(conn, "DOWNCO", stop=90.0)
    old = [live_order(conn, "NEWCO"), live_order(conn, "DOWNCO", side="sell")]
    rules_id = live_order(conn, "NEWCO", account="rules")
    pending(tmp_path, [buy("UPCO", target=110.0)])

    assert apply(conn, tmp_path) is True
    for order_id in old:
        order = _order(conn, order_id)
        assert (order["status"], order["status_reason"]) == ("cancelled", "replaced by the research run of 6:10 AM PT")
    [new] = live_orders(conn, "claude")
    assert (new["symbol"], new["side"], new["style"], new["type"]) == ("UPCO", "buy", "trend", "limit")
    assert (new["price"], new["stop"], new["target"], new["expires"]) == (99.0, 95.0, 110.0, "gtc")
    assert (new["source"], new["session_date"], new["reason"]) == (SOURCE, "2026-11-19", "pullback")
    assert json.loads(new["where_lines"]) == ["Claude's limit $99.00"]
    [position] = open_positions(conn, "claude")
    assert (position["id"], position["stop"], position["status"]) == (position_id, 90.0, "open")
    assert _order(conn, rules_id)["status"] == "open"
    assert not (tmp_path / PENDING_FILE).exists()


def test_empty_list_cancels_pending_orders(conn, tmp_path):
    order_id = live_order(conn)
    pending(tmp_path, [])
    assert apply(conn, tmp_path) is True
    assert _order(conn, order_id)["status"] == "cancelled"
    assert live_orders(conn, "claude") == []
    assert not (tmp_path / PENDING_FILE).exists()


def test_no_pending_file_changes_nothing(conn, tmp_path):
    order_id = live_order(conn)
    assert apply(conn, tmp_path) is False
    assert _order(conn, order_id)["status"] == "open"


def test_update_stop_moves_the_stop_and_logs_it(conn, tmp_path):
    position_id = hold(conn, "DOWNCO", stop=90.0)
    pending(tmp_path, [update_stop("DOWNCO", 95.0, "lock in")])
    apply(conn, tmp_path)
    position = conn.execute("SELECT * FROM positions WHERE id = ?", (position_id,)).fetchone()
    assert position["stop"] == 95.0
    assert _lines(position, 4) == ["2026-11-19: stop raised $90.00 → $95.00 (Claude: lock in)"]
    assert _claude_orders(conn) == []  # a stop update is not an order


def test_sell_order_carries_the_positions_style(conn, tmp_path):
    hold(conn, "DOWNCO", style="day")
    hold(conn, "UPCO", style="trend")
    pending(tmp_path, [sell("DOWNCO"), sell("UPCO", order="limit", price=105.0, reason="")])
    apply(conn, tmp_path)
    market, limit = _claude_orders(conn)
    assert (market["side"], market["style"], market["type"], market["price"]) == ("sell", "day", "market", None)
    assert json.loads(market["where_lines"]) == ["market order from Claude"]
    assert _lines(market, 1) == ["Claude: thesis broken", "Research run: 6:10 AM PT, claude-opus-5-5"]
    assert (limit["style"], limit["type"], limit["price"]) == ("trend", "limit", 105.0)
    assert json.loads(limit["where_lines"]) == ["Claude's limit $105.00"]
    assert _lines(limit, 1)[0] == "Claude gave no reason"


def test_dropped_entries_are_recorded_as_rejected_orders(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    _, dropped = validate([GOOD[0] | {"symbol": "NOPE"}, 7, GOOD[1] | {"order": "stop"}])
    pending(tmp_path, [], dropped)
    apply(conn, tmp_path)
    rows = _claude_orders(conn)
    assert [(r["symbol"], r["side"], r["status"], r["status_reason"]) for r in rows] == [
        ("NOPE", "buy", "rejected", "invalid in Claude's orders file: unknown symbol"),
        ("?", "buy", "rejected", "invalid in Claude's orders file: not an object"),
        ("DOWNCO", "sell", "rejected", "invalid in Claude's orders file: a sell must be market or limit"),
    ]
    nope = rows[0]
    assert (nope["style"], nope["type"], nope["price"], nope["stop"], nope["target"]) == ("trend", "limit", 99, 95, 110)
    assert (nope["reason"], nope["source"]) == ("pullback", SOURCE)
    assert _lines(nope, 6) == ["invalid in Claude's orders file: unknown symbol"]


def test_state_is_rechecked_at_apply_time(conn, tmp_path):
    hold(conn, "UPCO", stop=90.0)  # bought since the run
    hold(conn, "LEVX", stop=47.0)  # its stop was raised since the run
    slide_id = hold(conn, "SLIDE", stop=90.0)
    valid = [
        sell("DOWNCO"),  # its position closed since the run
        buy("UPCO"),
        update_stop("NEWCO"),
        update_stop("LEVX", 46.0),
        update_stop("SLIDE", 95.0),  # the price has fallen to $94 since the run
    ]
    pending(tmp_path, valid)
    apply(conn, tmp_path, prices=PRICES | {"SLIDE": 94.0})
    assert [(r["symbol"], r["side"], r["status"], r["status_reason"]) for r in _claude_orders(conn)] == [
        ("DOWNCO", "sell", "rejected", "no open position to sell"),
        ("UPCO", "buy", "rejected", "already held"),
        ("NEWCO", "sell", "rejected", "no open position"),
        ("LEVX", "sell", "rejected", "a stop can only move up"),
        ("SLIDE", "sell", "rejected", "stop must be below the current price"),
    ]
    stops = {p["symbol"]: p["stop"] for p in open_positions(conn, "claude")}
    assert stops == {"UPCO": 90.0, "LEVX": 47.0, "SLIDE": 90.0}
    assert _lines(conn.execute("SELECT * FROM positions WHERE id = ?", (slide_id,)).fetchone(), 4) == []


def test_stale_day_orders_are_not_applied(conn, tmp_path):
    hold(conn, "DOWNCO")
    valid = [buy("UPCO", style="day", expires="today"), buy("NEWCO", expires="gtc"), sell("DOWNCO", expires="today")]
    pending(tmp_path, valid, session=TODAY)
    apply(conn, tmp_path, now=pt(6, 15, 20))  # the next day
    upco, newco, downco = _claude_orders(conn)
    assert (upco["status"], upco["status_reason"]) == ("rejected", "expired before the server saw it")
    assert (downco["status"], downco["status_reason"]) == ("rejected", "expired before the server saw it")
    assert (newco["status"], newco["session_date"]) == ("open", "2026-11-19")


def test_todays_orders_from_an_evening_run_are_for_the_next_session(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    pending(tmp_path, [buy("UPCO", style="day", expires="today")], session=date(2026, 11, 20))
    apply(conn, tmp_path, now=pt(14, 5))  # Thursday after the close: the orders are for Friday
    [order] = live_orders(conn, "claude")
    assert (order["symbol"], order["session_date"]) == ("UPCO", "2026-11-20")


def test_claude_entry_log_quotes_the_reason_and_compares_with_the_plan(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    # a buy-zone plan: a limit at the 50-day $100.00, stop $96.00
    zone = asdict(trend_plan("UPCO", "Uptrend", price=110.0, ma50=100.0, ma200=80.0, atr=4.0, low_20d=90.0))
    # a buy-now plan at $100.00, stop $98.00
    now_plan = asdict(trend_plan("DOWNCO", "Uptrend", price=100.0, ma50=99.0, ma200=80.0, atr=2.0, low_20d=95.0))
    assert (zone["entry"], zone["stop"], now_plan["entry"], now_plan["stop"]) == (100.0, 96.0, 100.0, 98.0)
    valid = [
        buy("UPCO", price=101.20, stop=95.50),
        buy("NEWCO", price=100.05, stop=96.0, reason="as planned"),  # within 0.1% of the plan
        buy("DOWNCO", order="market", price=None, stop=97.50, reason="buy the open"),
        buy("LEVX", style="day", order="trigger", price=51.0, stop=49.0, expires="today", reason="breakout"),
    ]
    plans = {"trend": {"UPCO": zone, "NEWCO": zone | {"symbol": "NEWCO"}, "DOWNCO": now_plan}, "day": {}}
    pending(tmp_path, valid, plans=plans)
    apply(conn, tmp_path)
    upco, newco, downco, levx = _claude_orders(conn)
    assert _lines(upco, 1) == [
        "Claude: pullback",
        f"Rule plan at the time: {zone['line']}",
        "Claude adjusted the rule plan: entry +$1.20, stop −$0.50",
        "Research run: 6:10 AM PT, claude-opus-5-5",
    ]
    assert zone["line"] == "Buy zone: pullback to the 50-day $100.00 · stop $96.00 · risk 4.0%"
    assert _lines(newco, 1)[2] == "Claude followed the rule plan"
    assert _lines(downco, 1)[2] == "Claude adjusted the rule plan: stop −$0.50"  # a market order: the stop only
    assert json.loads(downco["where_lines"]) == ["market order from Claude"]
    assert _lines(levx, 1) == [
        "Claude: breakout", "Claude acted without a rule plan", "Research run: 6:10 AM PT, claude-opus-5-5"
    ]
    assert json.loads(levx["where_lines"]) == ["Claude's trigger $51.00"]


def test_claude_dip_order_is_compared_with_the_dip_plan(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    # a trigger at $101.00 (today's high × 1.001), stop $95.00, target $112.00
    plan = asdict(dip_plan("UPCO", day_high=101.0 / 1.001, low_10d=97.0, atr=4.0, ma20=112.0)) | {"stale": False}
    assert plan["line"] == "Dip buy above $101.00 · stop $95.00 · target $112.00"
    entry = buy("UPCO", style="dip", order="trigger", price=101.0, stop=95.0, target=110.0, expires="today")
    pending(tmp_path, [entry], plans={"trend": {}, "day": {}, "dip": {"UPCO": plan}})
    assert json.loads((tmp_path / PENDING_FILE).read_text(encoding="utf-8"))["plans"]["dip"] == {"UPCO": plan}
    apply(conn, tmp_path)
    [order] = _claude_orders(conn)
    assert (order["style"], order["status"], order["risk_fraction"]) == ("dip", "open", None)
    assert _lines(order, 1)[1:3] == [f"Rule plan at the time: {plan['line']}", "Claude followed the rule plan"]


def test_a_plan_that_is_not_ok_counts_as_no_plan(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    wait = asdict(trend_plan("UPCO", "Near the 200-day", price=99.0, ma50=95.0, ma200=100.0, atr=2.0, low_20d=80.0))
    assert wait["status"] == "wait"
    pending(tmp_path, [buy("UPCO", price=101.0, stop=97.0)], plans={"trend": {"UPCO": wait}, "day": {}})
    apply(conn, tmp_path)
    [order] = _claude_orders(conn)
    assert _lines(order, 1)[1:3] == [f"Rule plan at the time: {wait['line']}", "Claude acted without a rule plan"]


def test_claude_step_4_says_the_stop_and_target_are_claudes(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    pending(tmp_path, [buy("UPCO", order="market", price=None, target=110.0), buy("LEVX", order="market", price=None,
                                                                                 stop=47.0)])
    apply(conn, tmp_path)
    t = pt(6, 35)
    process_fills(conn, t, {"UPCO": Bar(t, 100, 100, 100, 100), "LEVX": Bar(t, 50, 50, 50, 50)}, {})
    upco, levx = open_positions(conn, "claude")
    assert _lines(upco, 4) == ["initial stop $95.00 = Claude's stop", "target $110.00 = Claude's target"]
    assert _lines(levx, 4) == ["initial stop $47.00 = Claude's stop", "no target"]


def test_a_stale_plan_is_marked_and_never_counts_as_followed(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    plan = asdict(dip_plan("UPCO", day_high=101.0 / 1.001, low_10d=97.0, atr=4.0, ma20=112.0)) | {"stale": True}
    entry = buy("UPCO", style="dip", order="trigger", price=101.0, stop=95.0, target=112.0, expires="today")
    pending(tmp_path, [entry], plans={"trend": {}, "day": {}, "dip": {"UPCO": plan}})
    apply(conn, tmp_path)
    [order] = _claude_orders(conn)
    assert _lines(order, 1)[1:3] == [
        f"Rule plan at the time: {plan['line']} (stale: from an earlier session)",
        "Claude acted without a current rule plan",
    ]


def test_a_huge_orders_file_applies_quickly_with_one_row_for_the_overflow(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    valid, dropped = validate([dict(GOOD[0])] * 5000, held={})
    pending(tmp_path, valid, dropped)
    started = time.perf_counter()
    assert apply(conn, tmp_path) is True
    assert time.perf_counter() - started < 5  # one rejected row per dropped entry took about 11 s
    rejected = [row for row in _claude_orders(conn) if row["status"] == "rejected"]
    assert len(rejected) <= 50 + 1
    assert [row["status_reason"] for row in rejected[:-1]] == ["invalid in Claude's orders file: duplicate buy"] * 49
    summary = rejected[-1]
    assert summary["symbol"] == "?"
    assert summary["status_reason"] == "4,950 more entries dropped: too many entries (limit 50)"
    assert _lines(summary, 6) == [summary["status_reason"]]
    assert len(live_orders(conn, "claude")) == 1


def test_hostile_entries_go_all_the_way_through(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    text = (
        '[{"symbol": "UPCO", "action": "buy", "style": "trend", "order": "limit", "price": 99, "stop": 95,'
        ' "expires": "gtc", "reason": "fine \\ud800 apart from a lone surrogate"},'
        ' {"symbol": "UP\\ud800", "action": "buy"},'
        ' {"symbol": "LEVX", "action": "buy", "style": "day", "order": "limit", "price": 1' + "0" * 400 + "},"
        ' {"symbol": "LEVX", "action": "buy", "stop": NaN, "target": [[[["deep"]]]], "reason": "\\ud800"}]'
    )
    valid, dropped = validate(parse_orders_text(text))
    assert reasons(dropped) == ["unknown symbol", "price must be a positive number", "stop must be a positive number"]
    pending(tmp_path, valid, dropped)
    assert apply(conn, tmp_path) is True
    rows = _claude_orders(conn)
    assert [(r["symbol"], r["status"]) for r in rows] == [("UPCO", "open"), ("UP?", "rejected"), ("LEVX", "rejected"),
                                                          ("LEVX", "rejected")]
    assert rows[0]["reason"] == "fine ? apart from a lone surrogate"
    assert rows[2]["price"] is None  # a 400-digit price is kept as text, never as a level
    assert rows[3]["reason"] == "?"


def test_a_file_handed_over_while_applying_is_kept_for_the_next_cycle(conn, tmp_path, monkeypatch):
    ensure_started(conn, pt(6, 0))
    pending(tmp_path, [buy("UPCO")])
    original, landed = orders._apply_entry, []

    def apply_and_hand_over_again(*args):
        if not landed:
            landed.append(True)
            pending(tmp_path, [buy("LEVX", price=49.0, stop=47.0)])  # a newer run lands mid-apply
        original(*args)

    monkeypatch.setattr(orders, "_apply_entry", apply_and_hand_over_again)
    assert apply(conn, tmp_path) is True
    assert [o["symbol"] for o in live_orders(conn, "claude")] == ["UPCO"]
    assert (tmp_path / PENDING_FILE).exists() and not (tmp_path / APPLYING_FILE).exists()

    assert apply(conn, tmp_path) is True
    assert [o["symbol"] for o in live_orders(conn, "claude")] == ["LEVX"]
    assert not (tmp_path / PENDING_FILE).exists() and not (tmp_path / APPLYING_FILE).exists()


def test_a_claimed_file_left_by_an_interrupted_cycle_is_applied_first(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    pending(tmp_path, [buy("UPCO")])
    (tmp_path / PENDING_FILE).replace(tmp_path / APPLYING_FILE)
    assert apply(conn, tmp_path) is True
    assert [o["symbol"] for o in live_orders(conn, "claude")] == ["UPCO"]
    assert not (tmp_path / APPLYING_FILE).exists()

    pending(tmp_path, [buy("UPCO")])
    (tmp_path / PENDING_FILE).replace(tmp_path / APPLYING_FILE)
    pending(tmp_path, [buy("LEVX", price=49.0, stop=47.0)])
    assert apply(conn, tmp_path) is True
    assert [o["symbol"] for o in live_orders(conn, "claude")] == ["LEVX"]  # the newer file wins
    assert not (tmp_path / PENDING_FILE).exists() and not (tmp_path / APPLYING_FILE).exists()


def test_a_file_that_cannot_be_claimed_waits_for_the_next_cycle(conn, tmp_path, monkeypatch, caplog):
    order_id = live_order(conn)
    pending(tmp_path, [buy("UPCO")])

    def locked(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(orders.os, "replace", locked)
    assert apply(conn, tmp_path) is False
    assert (tmp_path / PENDING_FILE).exists()
    assert _order(conn, order_id)["status"] == "open"
    assert "can't be claimed yet" in caplog.text


def test_an_unreadable_file_that_cannot_be_set_aside_never_raises(conn, tmp_path, monkeypatch, caplog):
    (tmp_path / PENDING_FILE).write_text("not json{", encoding="utf-8")
    real_replace = orders.os.replace

    def bad_file_locked(src, dst):
        if str(dst).endswith(BAD_FILE):
            raise PermissionError(5, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(orders.os, "replace", bad_file_locked)
    monkeypatch.setattr("tracker.snapshot.time.sleep", lambda seconds: None)
    assert apply(conn, tmp_path) is False
    assert "could not be set aside" in caplog.text


def test_setting_an_unreadable_file_aside_outlasts_a_brief_permission_error(conn, tmp_path, monkeypatch):
    (tmp_path / PENDING_FILE).write_text("not json{", encoding="utf-8")
    real_replace, failed = orders.os.replace, []

    def bad_file_busy_once(src, dst):
        if str(dst).endswith(BAD_FILE) and not failed:
            failed.append(dst)
            raise PermissionError(5, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(orders.os, "replace", bad_file_busy_once)
    monkeypatch.setattr("tracker.snapshot.time.sleep", lambda seconds: None)
    assert apply(conn, tmp_path) is False
    assert failed and (tmp_path / BAD_FILE).read_text(encoding="utf-8") == "not json{"
    assert not (tmp_path / APPLYING_FILE).exists()


@pytest.mark.parametrize("text", ["not json{", '{"valid": []}', "[]"])
def test_unreadable_pending_file_is_set_aside(conn, tmp_path, text):
    order_id = live_order(conn)
    (tmp_path / PENDING_FILE).write_text(text, encoding="utf-8")
    assert apply(conn, tmp_path) is False
    assert not (tmp_path / PENDING_FILE).exists()
    assert (tmp_path / "orders.pending.bad.json").read_text(encoding="utf-8") == text
    assert _order(conn, order_id)["status"] == "open"
    assert len(_claude_orders(conn)) == 1


# --- Shorts -------------------------------------------------------------------------


SHORT = {"symbol": "UPCO", "action": "buy", "side": "short", "style": "trend", "order": "limit", "price": 101,
         "stop": 105, "target": 93, "expires": "gtc", "reason": "failed rally at the 50-day"}


def test_a_short_entry_is_valid_with_its_stop_above_and_target_below():
    valid, dropped = validate([SHORT])
    assert dropped == []
    assert valid[0]["side"] == "short" and valid[0]["stop"] == 105.0 and valid[0]["target"] == 93.0


def test_an_entry_without_a_side_is_a_long():
    valid, _ = validate([GOOD[0]])
    assert valid[0]["side"] == "long"


@pytest.mark.parametrize("change, reason", [
    ({"stop": 99}, "a short's stop must be above the entry"),
    ({"target": 102}, "a short's target must be below the entry"),
    ({"style": "dip"}, "dip buys are long only"),
    ({"symbol": "LEVX", "style": "day", "price": 50, "stop": 52, "target": 45},
     "leveraged and inverse funds are never shorted"),
    ({"side": "sideways"}, "side must be long or short"),
])
def test_bad_shorts_are_dropped(change, reason):
    _, dropped = validate([SHORT | change])
    assert reasons(dropped) == [reason]


def test_cover_and_sell_must_match_the_position_side():
    held, shorts = {"DOWNCO": 110.0}, {"DOWNCO"}
    cover = {"symbol": "DOWNCO", "action": "cover", "order": "market", "reason": "covered"}
    sell = {"symbol": "DOWNCO", "action": "sell", "order": "market", "reason": "x"}
    valid, dropped = validate_orders([cover, sell], tickers=TICKERS, held=held, prices=PRICES, shorts=shorts)
    assert [v["action"] for v in valid] == ["cover"] and valid[0]["side"] == "short"
    assert reasons(dropped) == ["a sell closes a long; cover a short"]
    _, dropped = validate([cover])  # DOWNCO is held long here
    assert reasons(dropped) == ["no open short to cover"]


def test_a_short_stop_update_only_moves_down_and_stays_above_the_price():
    held, shorts = {"DOWNCO": 110.0}, {"DOWNCO"}
    run = lambda stop: validate_orders([update_stop(stop=stop)], tickers=TICKERS, held=held, prices=PRICES,
                                       shorts=shorts)
    assert run(105.0)[0][0]["stop"] == 105.0
    assert reasons(run(112.0)[1]) == ["a short's stop can only move down"]
    assert reasons(run(99.0)[1]) == ["a short's stop must be above the current price"]


def _hold_short(conn, stop=110.0):
    position_id = hold(conn, stop=stop)
    conn.execute("UPDATE positions SET side = 'short' WHERE id = ?", (position_id,))
    conn.commit()
    return position_id


def test_applying_a_short_places_a_sell_short_order(conn, tmp_path):
    ensure_started(conn, pt(6, 0))
    [valid], _ = validate([SHORT])
    pending(tmp_path, [valid], plans={"short": {"UPCO": {"line": "Short a rally", "status": "ok", "entry": 101.0,
                                                          "stop": 105.0}}})
    apply_pending(conn, tmp_path, pt(6, 20), PRICES)
    [order] = live_orders(conn, "claude")
    assert order["side"] == "short" and order["stop"] == 105.0 and order["target"] == 93.0
    log = json.loads(order["log"])[0]["lines"]
    assert "Claude followed the rule plan" in log


def test_applying_a_cover_and_a_lowered_stop_on_a_short(conn, tmp_path):
    position_id = _hold_short(conn)
    cover = {"symbol": "DOWNCO", "action": "cover", "side": "short", "style": None, "order": "market",
             "price": None, "stop": None, "target": None, "expires": "gtc", "reason": "covered"}
    pending(tmp_path, [update_stop(stop=104.0), cover])
    apply_pending(conn, tmp_path, pt(6, 20), PRICES)
    row = conn.execute("SELECT stop, log FROM positions WHERE id = ?", (position_id,)).fetchone()
    assert row["stop"] == 104.0 and "stop lowered" in row["log"]
    [order] = live_orders(conn, "claude")
    assert order["side"] == "cover"


def test_applying_a_sell_on_a_short_is_rejected(conn, tmp_path):
    _hold_short(conn)
    pending(tmp_path, [sell("DOWNCO")])
    apply_pending(conn, tmp_path, pt(6, 20), PRICES)
    row = conn.execute("SELECT status, status_reason FROM orders").fetchone()
    assert (row["status"], row["status_reason"]) == ("rejected", "a sell closes a long; cover a short")
