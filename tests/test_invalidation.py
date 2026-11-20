"""Setup invalidation and expiry of the Rules account's unfilled day, dip and trend-limit buys."""

import logging
import math

from tests.test_simulate import (  # noqa: F401  (conn is a fixture)
    DIP_PLAN,
    disc_meta,
    DIP_ROW,
    _lines,
    _order,
    _orders,
    conn,
    day_plan,
    dip_meta,
    flat,
    meta,
    pt,
    trend_meta,
    view,
)
from tracker import config
from tracker.accounts import place_order
from tracker.invalidation import STALE_REASON
from tracker.market import ET


def _day_row(symbol, *, price=100.2, rvol=None, move=None, atr_pct=None):
    row = {"symbol": symbol, "status": "ranked", "price": price, "atr": 2.0, "score": 70.0, "passes_gate": True}
    return row | {"rvol": rvol, "move": move, "atr_pct": atr_pct}


def _day(symbol="AAPL", plan=None, *, headlines=None, **row):
    """A meta with one day pick, its plan (an Up-case limit at $100, stop $99, by default) and its day row."""
    plan = plan or day_plan(symbol)
    out = meta(day=[_day_row(symbol, **row)], day_picks=[symbol], day_plans={symbol: plan})
    if headlines is not None:
        out["headlines"] = {symbol: headlines}
    return out


def _placed(conn, symbol="AAPL", at=(7, 0), **kwargs):
    """Place the symbol's day order at 7:00 AM PT with the price above the limit, so it stays unfilled."""
    m = _day(symbol, **kwargs)
    run_at(conn, at, m, {symbol: 100.5})
    [order] = [o for o in _orders(conn, symbol) if o["status"] == "open"]
    return order


def run_at(conn, at, m, closes):
    from tracker.simulate import run

    now = pt(*at)
    run(conn, now, m, view({symbol: flat(now, close) for symbol, close in closes.items()}))


def _headline(title, at, compound):
    return {"title": title, "source": "Wire", "url": "", "published": pt(*at).isoformat(), "compound": compound}


def _cancelled_with(conn, order_id, reason):
    row = _order(conn, order_id)
    assert (row["status"], row["status_reason"]) == ("cancelled", reason)
    assert _lines(row, 6)[0] == reason
    return row


# --- Cancel rules -----------------------------------------------------------------


def test_price_at_or_below_the_stop_cancels_before_the_fill(conn):
    order = _placed(conn)
    run_at(conn, (7, 5), _day(), {"AAPL": 98.9})  # the $100 limit would have filled on this bar
    row = _cancelled_with(
        conn, order["id"], "invalidated: price $98.90 fell to/below the setup's stop $99.00 before filling"
    )
    assert _lines(row, 6)[1] == "the 7:05 AM PT bar closed at $98.90, at or below the stop $99.00"
    assert conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 0


def test_price_exactly_at_the_stop_cancels(conn):
    order = _placed(conn)
    run_at(conn, (7, 5), _day(), {"AAPL": 99.0})
    _cancelled_with(conn, order["id"], "invalidated: price $99.00 fell to/below the setup's stop $99.00 before filling")


def test_vwap_trend_reversal_cancels_an_up_case_order(conn):
    order = _placed(conn)
    down = day_plan("AAPL", kind="down", entry=100.5, stop=99.9, target=101.5, vwap=100.5, slope=-0.005)
    run_at(conn, (7, 5), _day(plan=down, price=100.2), {"AAPL": 100.2})
    row = _cancelled_with(conn, order["id"], "invalidated: VWAP trend reversed (slope −0.5%/h)")
    assert _lines(row, 6)[1] == (
        "the day plan is now the Down case: slope −0.5%/h, under −0.3%/h, and the price $100.20 below VWAP $100.50"
    )


def test_a_down_case_plan_does_not_cancel_a_sideways_trigger(conn):
    sideways = day_plan("AAPL", kind="sideways", entry=101.0, stop=99.0, target=104.0, slope=0.0)
    order = _placed(conn, plan=sideways)
    down = day_plan("AAPL", kind="down", entry=100.5, stop=99.9, target=101.5, vwap=100.5, slope=-0.005)
    run_at(conn, (7, 5), _day(plan=down, price=100.2), {"AAPL": 100.2})
    assert _order(conn, order["id"])["status"] == "open"


def test_volume_drying_up_cancels_an_order_in_play_on_volume(conn):
    order = _placed(conn, rvol=2.0, move=0.001, atr_pct=0.02)  # in play on volume only
    assert order["in_play"] == "volume"
    run_at(conn, (7, 5), _day(rvol=0.8, move=0.001, atr_pct=0.02), {"AAPL": 100.5})
    row = _cancelled_with(conn, order["id"], "invalidated: volume dried up (RVOL 0.80)")
    assert _lines(row, 6)[1] == "in play on volume alone; RVOL now 0.80, under 1.0"


def test_volume_drying_up_leaves_an_order_in_play_on_its_move(conn):
    order = _placed(conn, rvol=2.0, move=0.03, atr_pct=0.02)  # the move alone also puts it in play
    assert order["in_play"] == "move and volume"
    run_at(conn, (7, 5), _day(rvol=0.8, move=0.03, atr_pct=0.02), {"AAPL": 100.5})
    assert _order(conn, order["id"])["status"] == "open"


def test_a_fresh_strongly_negative_headline_cancels(conn):
    order = _placed(conn, "UPCO")
    news = [
        _headline("Upco plunges after fraud probe", (7, 2), -0.62),
        _headline("Upco slips in early trade", (7, 3), -0.3),  # not strongly negative
        _headline("Upco recall widens", (6, 50), -0.9),  # before the order
        _headline("Rival plunges on fraud probe", (7, 4), -0.9),  # doesn't name the ticker
    ]
    run_at(conn, (7, 5), _day("UPCO", headlines=news), {"UPCO": 100.5})
    row = _cancelled_with(conn, order["id"], "invalidated: negative headline 'Upco plunges after fraud probe'")
    assert _lines(row, 6)[1] == "Wire, published 7:02 AM PT, after the order; sentiment −0.62, at or under −0.5"


def test_headlines_that_are_old_mild_or_about_others_cancel_nothing(conn):
    order = _placed(conn, "UPCO")
    news = [
        _headline("Upco slips in early trade", (7, 3), -0.49),
        _headline("Upco recall widens", (6, 50), -0.9),
        _headline("Rival plunges on fraud probe", (7, 4), -0.9),
    ]
    run_at(conn, (7, 5), _day("UPCO", headlines=news), {"UPCO": 100.5})
    assert _order(conn, order["id"])["status"] == "open"


def test_a_negative_headline_cancels_an_unfilled_trend_limit_but_not_a_close_above(conn):
    m = trend_meta(trend_picks=("BBB",), on_deck=("CCC",))
    run_at(conn, (6, 35), m, {"BBB": 110.0, "CCC": 99.0})
    limit, close_above = _orders(conn)
    assert (limit["type"], close_above["type"]) == ("limit", "close_above")
    m["headlines"] = {"BBB": [_headline("BBB guidance cut", (6, 40), -0.7)],
                      "CCC": [_headline("CCC guidance cut", (6, 40), -0.7)]}
    run_at(conn, (6, 45), m, {"BBB": 110.0, "CCC": 99.0})
    _cancelled_with(conn, limit["id"], "invalidated: negative headline 'BBB guidance cut'")
    assert _order(conn, close_above["id"])["status"] == "open"


def test_a_dip_order_below_its_stop_is_cancelled(conn):
    m = dip_meta(["DIPX"], {"DIPX": DIP_PLAN})
    run_at(conn, (7, 0), m, {"DIPX": 99.0})
    [order] = _orders(conn, "DIPX")
    run_at(conn, (7, 5), m, {"DIPX": 95.0})
    _cancelled_with(conn, order["id"], "invalidated: price $95.00 fell to/below the setup's stop $95.10 before filling")


# --- Expiry and re-placement --------------------------------------------------------


def test_an_unfilled_order_expires_after_45_minutes(conn):
    assert (config.ORDER_STALE_MINUTES, config.MAX_REPLACEMENTS_PER_TICKER) == (45, 2)
    order = _placed(conn)
    run_at(conn, (7, 40), _day(), {"AAPL": 100.5})
    assert _order(conn, order["id"])["status"] == "open"
    run_at(conn, (7, 45), _day(), {"AAPL": 100.5})
    row = _order(conn, order["id"])
    assert (row["status"], row["status_reason"]) == ("expired", "expired: unfilled for 45 min")
    assert STALE_REASON == "expired: unfilled for 45 min"
    assert _lines(row, 6) == ["expired: unfilled for 45 min", "placed at 7:00 AM PT; still unfilled at 7:45 AM PT"]
    assert [o["status"] for o in _orders(conn, "AAPL")] == ["expired"]  # not re-placed in the same cycle


def test_no_replacement_in_the_expiring_cycle_even_with_microseconds(conn):
    from tracker.simulate import run

    _placed(conn)
    now = pt(7, 45).replace(microsecond=500_000)
    run(conn, now, _day(), view({"AAPL": flat(now, 100.5)}))
    assert [o["status"] for o in _orders(conn, "AAPL")] == ["expired"]


def test_an_expired_pick_is_placed_again_at_most_twice(conn):
    _placed(conn)
    for at in [(7, 45), (7, 50), (8, 35), (8, 40), (9, 25), (9, 30), (9, 35)]:
        run_at(conn, at, _day(), {"AAPL": 100.5})
    statuses = [(o["status"], o["created_at"][11:16]) for o in _orders(conn, "AAPL")]
    assert statuses == [("expired", "10:00"), ("expired", "10:50"), ("expired", "11:40")]


def test_no_replacement_once_the_pick_is_gone_or_the_plan_is_invalid(conn):
    _placed(conn)
    run_at(conn, (7, 45), _day(), {"AAPL": 100.5})
    gone = _day() | {"day_picks": []}
    run_at(conn, (7, 50), gone, {"AAPL": 100.5})
    skip = _day(plan=day_plan("AAPL") | {"status": "skip"})
    run_at(conn, (7, 55), skip, {"AAPL": 100.5})
    assert len(_orders(conn, "AAPL")) == 1


def test_a_cancelled_order_is_not_replaced(conn):
    order = _placed(conn)
    run_at(conn, (7, 5), _day(), {"AAPL": 98.9})
    run_at(conn, (7, 10), _day(), {"AAPL": 100.5})
    assert [o["id"] for o in _orders(conn, "AAPL")] == [order["id"]]


def test_no_replacement_in_the_last_hour(conn):
    _placed(conn, at=(11, 20))
    run_at(conn, (12, 5), _day(), {"AAPL": 100.5})
    run_at(conn, (12, 10), _day(), {"AAPL": 100.5})
    [order] = _orders(conn, "AAPL")
    assert order["status_reason"] == STALE_REASON


def test_an_expired_dip_order_is_placed_again(conn):
    m = dip_meta(["DIPX"], {"DIPX": DIP_PLAN})
    run_at(conn, (7, 0), m, {"DIPX": 99.0})
    run_at(conn, (7, 45), m, {"DIPX": 99.0})
    run_at(conn, (7, 50), m, {"DIPX": 99.0})
    assert [o["status"] for o in _orders(conn, "DIPX")] == ["expired", "open"]


# --- What is left alone ----------------------------------------------------------------


def test_claude_orders_are_untouched(conn):
    run_at(conn, (7, 0), meta(), {})  # starts the accounts
    order_id = place_order(
        conn, "claude", symbol="UPCO", side="buy", style="day", type="trigger", price=105.0, stop=99.0,
        target=110.0, expires="today", session_date=pt(7, 0).astimezone(ET).date(), reason="Claude's",
        source="claude", why=["Claude's"], where=[], now=pt(7, 0),
    )
    m = _day("UPCO", headlines=[_headline("Upco plunges", (7, 30), -0.9)], rvol=0.5)
    run_at(conn, (8, 0), m, {"UPCO": 98.0})
    assert _order(conn, order_id)["status"] == "open"


def test_non_finite_inputs_are_skipped_and_logged(conn, caplog):
    order = _placed(conn, "UPCO", rvol=2.0, move=0.001, atr_pct=0.02)
    down = day_plan("UPCO", kind="down", vwap=100.5, slope=math.nan)
    news = [_headline("Upco plunges", (7, 2), math.nan)]
    with caplog.at_level(logging.WARNING, logger="tracker.invalidation"):
        run_at(conn, (7, 5), _day("UPCO", plan=down, headlines=news, rvol=math.nan), {"UPCO": 100.5})
    assert _order(conn, order["id"])["status"] == "open"
    messages = " ".join(record.getMessage() for record in caplog.records)
    assert "slope" in messages and "RVOL" in messages and "sentiment" in messages


def test_a_non_finite_bar_price_cancels_nothing(conn, caplog):
    from tracker.accounts import Bar
    from tracker.simulate import run

    order = _placed(conn)
    now = pt(7, 5)
    with caplog.at_level(logging.WARNING, logger="tracker.invalidation"):
        run(conn, now, _day(), view({"AAPL": Bar(now, math.nan, math.nan, math.nan, math.nan)}))
    assert _order(conn, order["id"])["status"] == "open"
    assert "price" in caplog.text


def test_a_negative_headline_cancels_an_unfilled_discount_tranche_limit(conn):
    m = disc_meta()
    run_at(conn, (7, 0), m, {"DISC": 75.0})
    limits = [o for o in _orders(conn, "DISC") if o["type"] == "limit"]
    assert len(limits) == 2
    m["headlines"] = {"DISC": [_headline("DISC accounting probe", (7, 2), -0.8)]}
    run_at(conn, (7, 5), m, {"DISC": 74.0})
    for o in limits:
        _cancelled_with(conn, o["id"], "invalidated: negative headline 'DISC accounting probe'")
