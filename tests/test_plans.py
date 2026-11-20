import json
from dataclasses import asdict
from datetime import date, datetime, time

import pandas as pd
import pytest

from tests.series import daily_frame, session_frame
from tracker.market import ET, PT
from tracker.plans import (
    Plan,
    actionable_picks,
    choose_plan,
    day_badge,
    day_levels,
    day_plan,
    dip_plan,
    discount_plan,
    discount_quality,
    is_actionable,
    money,
    regular_bars,
    slope_per_hour,
    trend_plan,
    vwap,
)
from tracker.scoring import DayResult

WEDNESDAY = date(2026, 11, 18)
THURSDAY = date(2026, 11, 19)
BLACK_FRIDAY = date(2026, 11, 27)  # NYSE early close: the regular session ends at 1:00 PM ET
DAILY = daily_frame([97.0, 98.0, 102.0], start="2026-11-17")  # Tue 17, Wed 18, Thu 19


def test_money():
    values = (1234.5, 0.91, 336.865, 1_000_000, -2178.48)
    assert [money(v) for v in values] == ["$1,234.50", "$0.91", "$336.87", "$1,000,000.00", "-$2,178.48"]


# --- Trend plans ----------------------------------------------------------------


def test_trend_plan_aapl_buy_now():
    p = trend_plan("AAPL", "Uptrend", price=349.21, ma50=341.37, ma200=300.0, atr=9.01, low_20d=330.0)
    assert (p.kind, p.status, p.order, p.entry) == ("buy_now", "ok", "market", 349.21)
    assert p.stop == pytest.approx(336.865) and p.risk_pct == pytest.approx(0.0354, abs=0.0001)
    assert p.headline == "Buy now, up to $351.61"
    assert p.line == "Buy now, up to $351.61 · stop $336.87 · risk 3.5%"


def test_trend_plan_aapl_rule_and_cap():
    p = trend_plan("AAPL", "Uptrend", price=349.21, ma50=341.37, ma200=300.0, atr=9.01, low_20d=330.0)
    assert p.inputs["cap"] == pytest.approx(351.6111) and p.style == "trend"
    assert p.rule == (
        "Price is within 3% of its 50-day average ($341.37), so buy now, up to $351.61. Stop a little under the "
        "50-day: the lower of the 50-day minus half a typical day's range and the entry minus one typical day's "
        "range ($9.01)."
    )


def test_trend_plan_buy_zone():
    p = trend_plan("X", "Uptrend", price=110, ma50=100, ma200=90, atr=4, low_20d=95)
    assert (p.kind, p.order, p.entry, p.stop) == ("buy_zone", "limit", 100, 96)
    assert p.line == "Buy zone: pullback to the 50-day $100.00 · stop $96.00 · risk 4.0%"


def test_trend_plan_pullback_in_uptrend_is_a_pick():
    p = trend_plan("X", "Pullback in uptrend", price=98, ma50=100, ma200=90, atr=4, low_20d=95)
    assert (p.kind, p.status, p.entry, p.stop) == ("buy_now", "ok", 98, 94)


def test_trend_plan_ge_wait():
    p = trend_plan("GE", "Near the 200-day", price=315.0, ma50=330.0, ma200=326.79 / 1.01, atr=8.0, low_20d=278.37)
    assert (p.kind, p.status, p.order) == ("on_deck", "wait", "close_above")
    assert p.entry == pytest.approx(326.79) and p.stop == pytest.approx(278.37) and p.risk_pct == pytest.approx(0.148, abs=0.0005)
    assert p.line == "Wait: risk too wide (14.8%) · buy only on a close above $326.79"


def test_trend_plan_on_deck_ok():
    p = trend_plan("X", "Turning up", price=96, ma50=92, ma200=100, atr=3, low_20d=99)
    assert p.status == "ok" and p.entry == pytest.approx(101) and p.stop == pytest.approx(98)  # one ATR is wider than the 20-day low
    assert p.line == "Buy only on a close above $101.00 · stop $98.00 · risk 3.0%"


def test_trend_plan_other_labels_have_no_buy():
    p = trend_plan("X", "Downtrend", price=80, ma50=90, ma200=100, atr=3, low_20d=78)
    assert (p.kind, p.status, p.order, p.entry) == ("none", "no_buy", None, None)
    assert p.line == "No buy. Becomes a candidate above $101.00"


TREND_PLANS_WITH_ENTRIES = [
    ("Uptrend", dict(price=349.21, ma50=341.37, ma200=300.0, atr=9.01, low_20d=330.0)),
    ("Uptrend", dict(price=110, ma50=100, ma200=90, atr=4, low_20d=95)),
    ("Near the 200-day", dict(price=315.0, ma50=330.0, ma200=326.79 / 1.01, atr=8.0, low_20d=278.37)),
    ("Turning up", dict(price=96, ma50=92, ma200=100, atr=3, low_20d=99)),
]


@pytest.mark.parametrize("setup, levels", TREND_PLANS_WITH_ENTRIES)
def test_every_trend_stop_is_at_least_one_atr_below_entry(setup, levels):
    p = trend_plan("X", setup, **levels)
    assert p.entry - p.stop >= levels["atr"] - 1e-9


# --- Day levels -----------------------------------------------------------------


def test_day_levels_agq_skip():
    p = day_levels("AGQ", price=34.20, vwap=34.55, slope=-0.006, window_low=34.05, window_high=34.90,
                   avg_abs_change=0.05, atr=0.91 / 0.3, prev_close=35.86, day_high=36.56)
    assert (p.kind, p.order, p.entry) == ("down", "trigger", 34.55)
    assert p.stop == pytest.approx(33.64) and p.target == 35.86
    assert round(p.reward_risk, 2) == 1.44 and p.status == "skip"
    assert p.line == "Skip: poor reward vs risk (1.44)"


def test_day_levels_up_case():
    p = day_levels("X", price=101, vwap=100, slope=0.005, window_low=99.5, window_high=101.5,
                   avg_abs_change=0.2, atr=3, prev_close=98, day_high=101.5)
    assert (p.kind, p.order, p.entry, p.target, p.status) == ("up", "limit", 100, 101.5, "ok")
    assert p.stop == pytest.approx(99.45)
    assert p.line == "Pullback buy at $100.00 · stop $99.45 · target $101.50"


def test_day_levels_down_case_with_room_to_the_target():
    p = day_levels("X", price=99, vwap=100, slope=-0.01, window_low=98, window_high=101,
                   avg_abs_change=0.2, atr=2, prev_close=102, day_high=103)
    assert (p.kind, p.status, p.target) == ("down", "ok", 102) and p.stop == pytest.approx(99.4)
    assert p.line == "No buy yet: buy only if it climbs back above VWAP $100.00 · stop $99.40 · target $102.00"


def test_day_levels_sideways_with_nothing_above_uses_the_1_5r_target():
    p = day_levels("X", price=100, vwap=100.2, slope=0.001, window_low=99, window_high=101,
                   avg_abs_change=0.2, atr=3, prev_close=98, day_high=101)
    assert p.kind == "sideways" and p.entry == pytest.approx(101.101) and p.stop == 99
    assert p.target == pytest.approx(104.2525) and p.reward_risk == pytest.approx(1.5) and p.status == "ok"
    assert p.line == "Breakout buy above $101.10 · stop $99.00 · target $104.25"


def test_day_levels_stop_at_or_above_entry_is_no_valid_plan():
    p = day_levels("X", price=99, vwap=100, slope=-0.01, window_low=98, window_high=101,
                   avg_abs_change=0.2, atr=0.0, prev_close=102, day_high=103)
    assert p.status == "no_plan" and p.line == "No valid plan" and p.entry is None


SIDEWAYS_LEVELS = dict(vwap=100, window_low=99, window_high=101, avg_abs_change=0.2, atr=3, prev_close=98, day_high=101)


@pytest.mark.parametrize("slope, price", [(0.003, 101), (-0.003, 99)])
def test_slope_threshold_is_strict(slope, price):
    assert day_levels("X", price=price, slope=slope, **SIDEWAYS_LEVELS).kind == "sideways"


def test_rising_but_below_vwap_is_sideways():
    assert day_levels("X", price=99, slope=0.01, **SIDEWAYS_LEVELS).kind == "sideways"


def test_falling_but_above_vwap_is_sideways():
    assert day_levels("X", price=101, slope=-0.01, **SIDEWAYS_LEVELS).kind == "sideways"


# --- Every kind says its rule in words -------------------------------------------


def assert_rule_in_words(rule, number, extra_sentences=0):
    assert number in rule and rule.endswith(".") and rule.count(". ") <= 1 + extra_sentences  # one or two sentences


TREND_RULES = {
    "buy_now": (*TREND_PLANS_WITH_ENTRIES[0], "$351.61"),
    "buy_zone": (*TREND_PLANS_WITH_ENTRIES[1], "$100.00"),
    "on_deck wait": (*TREND_PLANS_WITH_ENTRIES[2], "14.8%"),
    "on_deck": (*TREND_PLANS_WITH_ENTRIES[3], "$101.00"),
    "none": ("Downtrend", dict(price=80, ma50=90, ma200=100, atr=3, low_20d=78), "$101.00"),
}
DAY_RULES = {"up": (0.005, 101, "$100.00"), "down": (-0.005, 99, "$100.00"), "sideways": (0.0, 100, "$101.10")}


@pytest.mark.parametrize("setup, levels, number", TREND_RULES.values(), ids=TREND_RULES.keys())
def test_every_trend_kind_states_its_rule_with_its_numbers(setup, levels, number):
    assert_rule_in_words(trend_plan("X", setup, **levels).rule, number)


@pytest.mark.parametrize("slope, price, number", DAY_RULES.values(), ids=DAY_RULES.keys())
def test_every_day_kind_states_its_rule_with_its_numbers(slope, price, number):
    p = day_levels("X", price=price, slope=slope, **SIDEWAYS_LEVELS)
    assert_rule_in_words(p.rule, number, extra_sentences=p.status == "skip")  # a skip adds the reason it skips


def test_skip_rule_says_why():
    p = day_levels("AGQ", price=34.20, vwap=34.55, slope=-0.006, window_low=34.05, window_high=34.90,
                   avg_abs_change=0.05, atr=0.91 / 0.3, prev_close=35.86, day_high=36.56)
    assert p.status == "skip" and p.rule.endswith(". Reward:risk is 1.44, under the 1.5 minimum, so skip.")
    ok = day_levels("X", price=100, slope=0.0, **SIDEWAYS_LEVELS)
    assert ok.status == "ok" and "skip" not in ok.rule


# --- Numbers that aren't numbers --------------------------------------------------

NAN, INF = float("nan"), float("inf")
DAY_INPUTS = dict(price=100, slope=0.0, **SIDEWAYS_LEVELS)  # an "ok" sideways plan
AAPL = dict(price=349.21, ma50=341.37, ma200=300.0, atr=9.01, low_20d=330.0)


@pytest.mark.parametrize("bad", [NAN, INF, -INF, None])
@pytest.mark.parametrize("name", list(DAY_INPUTS))
def test_day_levels_from_a_non_finite_number_are_no_plan(name, bad):
    p = day_levels("X", **DAY_INPUTS | {name: bad})
    assert (p.status, p.entry, p.stop, p.target, p.line) == ("no_plan", None, None, None, "No valid plan")
    assert "missing from the price data" in p.rule
    json.dumps(asdict(p), allow_nan=False)


@pytest.mark.parametrize("bad", [NAN, INF, None])
@pytest.mark.parametrize("name", list(AAPL))
@pytest.mark.parametrize("setup", ["Uptrend", "Near the 200-day", "Downtrend"])
def test_trend_plan_from_a_non_finite_number_is_no_plan(setup, name, bad):
    p = trend_plan("X", setup, **AAPL | {name: bad})
    assert (p.status, p.kind, p.entry, p.stop, p.line) == ("no_plan", "none", None, None, "No valid plan")
    json.dumps(asdict(p), allow_nan=False)


def test_no_plan_rule_names_what_is_missing():
    p = trend_plan("GE", "Near the 200-day", price=315.0, ma50=330.0, ma200=323.55, atr=NAN, low_20d=NAN)
    assert p.rule == (
        "The typical day's range and the 20-day low are missing from the price data, so there is no valid plan."
    )
    assert (p.inputs["atr"], p.inputs["low_20d"], p.inputs["ma200"]) == (None, None, 323.55)
    p = day_levels("AGQ", price=34.20, vwap=NAN, slope=-0.006, window_low=34.05, window_high=34.90,
                   avg_abs_change=0.05, atr=0.91 / 0.3, prev_close=35.86, day_high=36.56)
    assert p.rule == "VWAP is missing from the price data, so there is no valid plan." and p.kind == "none"


# --- Bars, VWAP and slope -------------------------------------------------------


def test_regular_bars_keep_that_day_from_the_open_to_the_close():
    frame = pd.concat(
        [
            session_frame(WEDNESDAY, [1.0] * 78),
            session_frame(THURSDAY, [2.0] * 66, start=time(4, 0)),  # pre-market, 4:00 to 9:25 ET
            session_frame(THURSDAY, [3.0] * 78),  # regular, 9:30 to 15:55 ET
            session_frame(THURSDAY, [4.0] * 48, start=time(16, 0)),  # after-hours, 16:00 to 19:55 ET
        ]
    )
    bars = regular_bars(frame, THURSDAY)
    assert len(bars) == 78 and set(bars["close"]) == {3.0}
    assert (bars.index[0].time(), bars.index[-1].time()) == (time(9, 30), time(15, 55))


def test_regular_bars_stop_at_an_early_close():
    bars = regular_bars(session_frame(BLACK_FRIDAY, [1.0] * 78), BLACK_FRIDAY)  # Yahoo's bars run on to 15:55 ET
    assert len(bars) == 42 and bars.index[-1].time() == time(12, 55)


def test_vwap_uses_typical_price_and_skips_empty_bars():
    bars = session_frame(THURSDAY, [100.0, 102.0, 500.0])
    bars.loc[bars.index[2], "volume"] = 0.0
    assert vwap(bars) == pytest.approx(101.0)
    bars.loc[bars.index[0], "high"] = 103.0  # the first bar's typical price is now above its close
    assert vwap(bars) == pytest.approx(((103 + 99.95 + 100) / 3 + 102) / 2)


def test_vwap_falls_back_to_close():
    bars = session_frame(THURSDAY, [100.0, 110.0])[["close", "volume"]]
    bars["volume"] = [3.0, 1.0]
    assert vwap(bars) == pytest.approx(102.5)
    assert vwap(bars.assign(volume=0.0)) is None


def test_slope_per_hour():
    closes = session_frame(THURSDAY, [100 + 0.1 * i for i in range(13)])["close"]
    assert slope_per_hour(closes) == pytest.approx(1.2 / 100.6, rel=1e-6)
    assert slope_per_hour(closes.iloc[:1]) == 0


# --- Day plans from bars --------------------------------------------------------


def test_day_plan_uses_the_last_two_hours():
    closes = [100 + 0.1 * i for i in range(30)]  # 9:30 to 11:55 ET
    p = day_plan("X", session_frame(THURSDAY, closes), DAILY, 102.9, 2.0, datetime(2026, 11, 19, 12, 0, tzinfo=ET))
    assert p.inputs["window_bars"] == 24 and p.kind == "up" and p.for_next_session is False
    assert p.inputs["prev_close"] == 98.0 and p.inputs["session"] == "2026-11-19" and p.style == "day"
    assert p.inputs["window_low"] == pytest.approx(100.55) and p.inputs["window_high"] == pytest.approx(102.95)
    assert p.inputs["avg_abs_change"] == pytest.approx(0.1) and p.inputs["vwap"] == pytest.approx(101.45)
    assert p.inputs["slope"] == pytest.approx(1.2 / 101.75, rel=1e-6) and p.inputs["day_high"] == pytest.approx(102.95)
    assert set(p.inputs) == {
        "vwap",
        "slope",
        "window_bars",
        "window_low",
        "window_high",
        "avg_abs_change",
        "atr",
        "prev_close",
        "day_high",
        "session",
    }


def test_day_plan_since_the_open_when_shorter():
    closes = [100 + 0.1 * i for i in range(6)]  # 9:30 to 9:55 ET
    p = day_plan("X", session_frame(THURSDAY, closes), DAILY, 100.5, 2.0, datetime(2026, 11, 19, 10, 0, tzinfo=ET))
    assert p.inputs["window_bars"] == 6


def test_day_plan_outside_the_session_is_for_the_next_one():
    intraday = pd.concat(
        [
            session_frame(WEDNESDAY, [100.0] * 78),
            session_frame(WEDNESDAY, [150.0] * 48, start=time(16, 0)),  # after-hours: not part of the plan
            session_frame(THURSDAY, [120.0] * 57, start=time(4, 0)),  # pre-market, 4:00 to 8:40 ET
        ]
    )
    p = day_plan("X", intraday, DAILY, 120.0, 2.0, datetime(2026, 11, 19, 5, 45, tzinfo=PT))
    assert p.inputs["session"] == "2026-11-18" and p.for_next_session is True and p.inputs["window_bars"] == 24
    assert p.inputs["day_high"] == pytest.approx(100.05) and p.inputs["prev_close"] == 97.0


def test_day_plan_before_todays_first_bar_is_for_the_next_session():
    p = day_plan("X", session_frame(WEDNESDAY, [100.0] * 78), DAILY, 100.0, 2.0, datetime(2026, 11, 19, 9, 32, tzinfo=ET))
    assert p.inputs["session"] == "2026-11-18" and p.for_next_session is True  # the regular session, but yesterday's bars


def test_day_plan_ignores_bars_after_now():
    closes = [100 + 0.1 * i for i in range(30)]  # 9:30 to 11:55 ET
    p = day_plan("X", session_frame(THURSDAY, closes), DAILY, 100.5, 2.0, datetime(2026, 11, 19, 9, 55, tzinfo=ET))
    assert p.inputs["window_bars"] == 6 and p.inputs["day_high"] == pytest.approx(100.55)  # 9:30 to 9:55 ET


def test_day_plan_on_an_early_close_ends_at_1_pm_et():
    bars = session_frame(BLACK_FRIDAY, [100.0] * 42 + [130.0] * 36)  # Yahoo's bars from 13:00 ET are after-hours
    p = day_plan("X", bars, DAILY, 100.0, 2.0, datetime(2026, 11, 27, 13, 30, tzinfo=ET))
    assert p.inputs["session"] == "2026-11-27" and p.for_next_session is True
    assert p.inputs["window_bars"] == 24 and p.inputs["day_high"] == pytest.approx(100.05)


def test_day_plan_with_one_bar_is_no_plan():
    p = day_plan("X", session_frame(THURSDAY, [100.0]), DAILY, 100.0, 2.0, datetime(2026, 11, 19, 9, 35, tzinfo=ET))
    assert p.status == "no_plan" and p.line == "No valid plan" and p.entry is None


def test_day_plan_without_regular_bars_or_volume_is_no_plan():
    pre_market = session_frame(THURSDAY, [100.0] * 6, start=time(8, 0))
    now = datetime(2026, 11, 19, 9, 0, tzinfo=ET)
    assert day_plan("X", pre_market, DAILY, 100.0, 2.0, now).status == "no_plan"
    no_volume = session_frame(THURSDAY, [100.0] * 6, volume=0.0)
    assert day_plan("X", no_volume, DAILY, 100.0, 2.0, datetime(2026, 11, 19, 10, 0, tzinfo=ET)).status == "no_plan"


# --- Actionable picks and badges ------------------------------------------------


def day_row(symbol="X", *, score=50.0, gate=True, price=100.0, atr=2.0):
    return DayResult(symbol, "ranked", price=price, atr=atr, score=score, passes_gate=gate)


def day_plan_with(symbol="X", *, entry=100.0, status="ok"):
    return Plan(symbol, "day", "sideways", status, order="trigger", entry=entry)


def test_is_actionable_needs_gate_plan_and_reach():
    assert not is_actionable(day_row(gate=False), day_plan_with())
    assert not is_actionable(day_row(), day_plan_with(status="skip"))
    assert is_actionable(day_row(), day_plan_with(entry=101.0))  # exactly 0.5 × ATR away
    assert is_actionable(day_row(), day_plan_with(entry=99.0))
    assert not is_actionable(day_row(), day_plan_with(entry=101.2))  # 0.6 × ATR away
    assert not is_actionable(day_row(), None)


def test_actionable_picks_are_the_top_three_by_score():
    rows = [day_row(s, score=v) for s, v in [("SKIP", 95), ("D", 60), ("B", 80), ("A", 90), ("C", 70)]]
    plans = {r.symbol: day_plan_with(r.symbol) for r in rows} | {"SKIP": day_plan_with("SKIP", status="skip")}
    assert actionable_picks(rows, plans) == ["A", "B", "C"]


def test_day_badges():
    picks = ["P"]
    assert day_badge(day_row("P"), day_plan_with("P"), picks) == "Pick"
    assert day_badge(day_row("I"), day_plan_with("I"), picks) == "In play"  # ok, but not among the picks
    assert day_badge(day_row("S"), day_plan_with("S", status="skip"), picks) == "Skip"
    assert day_badge(day_row("N"), None, picks) == "Skip"
    assert day_badge(day_row("Q", gate=False), day_plan_with("Q"), picks) == "Quiet"


# --- Dip plans (A21) ------------------------------------------------------------


def test_dip_plan_worked_example():
    p = dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=110.1)
    assert (p.style, p.kind, p.order, p.status) == ("dip", "dip", "trigger", "ok")
    assert p.entry == pytest.approx(100.1) and p.stop == pytest.approx(95.1) and p.target == pytest.approx(110.1)
    assert p.reward_risk == pytest.approx(2.0) and p.risk_pct == pytest.approx(0.04995, abs=1e-5)
    assert p.headline == "Dip buy above $100.10"
    assert p.line == "Dip buy above $100.10 · stop $95.10 · target $110.10"
    assert p.inputs["time_stop_days"] == 10 and "10 trading days" in p.rule
    expected = {"day_high": 100.0, "low_10d": 97.1, "atr": 4.0, "ma20": 110.1, "time_stop_days": 10}
    assert p.inputs == pytest.approx(expected)
    for words in ("today's high ($100.00) × 1.001", "the 10-day low ($97.10) less half a typical day's range",
                  "the 20-day average ($110.10)", "snap-back"):
        assert words in p.rule
    json.dumps(asdict(p), allow_nan=False)


def test_dip_plan_skip():
    # the rebound upgrade lowered the minimum from 1.5 to 1.25 (the backtest's choice): 1.40 now passes
    assert dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=107.1).status == "ok"
    p = dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=106.1)
    assert p.status == "skip" and round(p.reward_risk, 2) == 1.2
    assert p.headline == "Skip: poor reward vs risk" and p.line == "Skip: poor reward vs risk (1.20)"
    assert p.entry == pytest.approx(100.1) and p.stop == pytest.approx(95.1) and p.target == pytest.approx(106.1)
    assert p.rule.endswith("Reward:risk is 1.20, under the 1.25 minimum, so skip.")


def test_dip_plan_no_room_to_the_20_day():
    p = dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=100.0)
    assert p.status == "skip" and p.headline == "Skip: poor reward vs risk"
    assert p.line == "Skip: no room up to the 20-day ($100.00)"
    assert p.entry == pytest.approx(100.1) and p.target == pytest.approx(100.0)


def test_dip_plan_missing_input():
    p = dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=float("nan"), ma20=110.1)
    assert (p.style, p.status, p.headline) == ("dip", "no_plan", "No valid plan")
    assert p.inputs["atr"] is None and "the typical day's range" in p.rule.lower()
    assert p.entry is None and p.stop is None
    json.dumps(asdict(p), allow_nan=False)


def test_dip_plan_stop_not_below_the_entry_is_no_plan():
    p = dip_plan("DIPX", day_high=100.0, low_10d=101.0, atr=0.0, ma20=110.1)
    assert p.status == "no_plan" and p.headline == "No valid plan" and "would not be below the entry" in p.rule


def test_dip_plan_targets_half_the_fall_back_up():
    p = dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=101.0, drop_high=125.1)
    assert p.status == "ok" and p.target == pytest.approx(111.1) and p.reward_risk == pytest.approx(2.2)
    assert p.inputs["drop_high"] == 125.1
    assert "Target $111.10, 50% of the fall back up from the 10-day low ($97.10) to where it started ($125.10)" in p.rule
    assert p.line == "Dip buy above $100.10 · stop $95.10 · target $111.10"


def test_dip_plan_without_a_usable_drop_high_targets_the_20_day():
    for high in (None, float("nan"), 90.0):
        p = dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=110.1, drop_high=high)
        assert p.target == pytest.approx(110.1) and "drop_high" not in p.inputs


def test_dip_plan_retrace_with_no_room_says_so():
    p = dip_plan("DIPX", day_high=100.0, low_10d=97.1, atr=4.0, ma20=101.0, drop_high=101.0)
    assert p.status == "skip" and p.line == "Skip: no room up to $99.05"


# --- Discount ladders ---------------------------------------------------------------------------


def test_discount_ladder_one_tranche_now():
    p = discount_plan("DISC", price=75.0, high_52w=100.0, atr=3.0, quality=(True, "quality 90"))
    assert (p.style, p.kind, p.status, p.order) == ("discount", "discount", "ok", "market")
    assert [(t["n"], t["level"], t["now"]) for t in p.ladder] == [(1, 80.0, True), (2, 70.0, False), (3, 60.0, False)]
    # planned average (75 + 70 + 60) / 3 = 68.33; the stop 25% under it; sell half halfway back to 100
    assert p.inputs["average"] == pytest.approx(68.3333, abs=1e-4)
    assert p.stop == pytest.approx(51.25) and p.target == pytest.approx(84.1667, abs=1e-4)
    assert p.entry == 75.0 and p.risk_pct == pytest.approx(0.25) and p.reward_risk == pytest.approx(0.927, abs=0.001)
    assert p.headline == "Discount buy: 1st tranche now, more at $70.00 and $60.00"
    assert p.line == "Discount buy: 1st tranche now, more at $70.00 and $60.00 · stop $51.25 · sell half at $84.17"
    for words in ("25% under its 52-week high ($100.00), and quality 90", "$80.00 (20% under), $70.00 (30% under), "
                  "$60.00 (40% under)", "the first is above the price ($75.00)", "trails 3.5 typical day's ranges",
                  "after 252 trading days"):
        assert words in p.rule
    json.dumps(asdict(p), allow_nan=False)


def test_discount_ladder_two_and_three_tranches_now():
    two = discount_plan("DISC", price=65.0, high_52w=100.0, atr=3.0)
    assert two.headline == "Discount buy: 2 tranches now, the last at $60.00"
    assert [t["now"] for t in two.ladder] == [True, True, False]
    three = discount_plan("DISC", price=50.0, high_52w=100.0, atr=3.0)
    assert three.headline == "Discount buy: all 3 tranches now" and three.stop == pytest.approx(37.5)


def test_discount_names_the_all_time_high_when_higher():
    p = discount_plan("DISC", price=75.0, high_52w=100.0, atr=3.0, high_all=180.0)
    assert p.inputs["high_all"] == 180.0 and "highest price in the history held is $180.00" in p.rule


def test_discount_no_buy_cases():
    near = discount_plan("DISC", price=85.0, high_52w=100.0, atr=3.0)
    assert near.status == "no_buy" and near.headline == "No discount yet: first buy at $80.00" and near.stop is None
    knife = discount_plan("DISC", price=35.0, high_52w=100.0, atr=3.0)
    assert knife.status == "no_buy" and knife.headline == "No buy: 65% under its high, a falling knife"
    assert "back above $40.00" in knife.rule
    weak = discount_plan("DISC", price=70.0, high_52w=100.0, atr=3.0, quality=(False, "quality is 33, under 60"))
    assert weak.status == "no_buy" and weak.headline == "No discount buy: fails the quality check"
    assert weak.rule == "30% under its 52-week high ($100.00), but quality is 33, under 60, so no discount ladder."
    assert discount_plan("DISC", price=70.0, high_52w=float("nan"), atr=3.0).status == "no_plan"


def best_with(**scores):
    return {"total": scores.pop("total", 60.0),
            "components": [{"key": key, "score": score} for key, score in scores.items()]}


def test_discount_quality_gate():
    assert discount_quality("stock", best_with(quality=100, analysts=87), {"profit_margin": 0.31}) == (
        True, "quality 100, profit margin 31%, analysts 87")
    assert discount_quality("stock", best_with(quality=33, analysts=85), {"profit_margin": 0.26}) == (
        False, "quality is 33, under 60")
    assert discount_quality("stock", best_with(quality=67, analysts=55), {"profit_margin": -0.2}) == (
        False, "it loses money (profit margin -20%)")
    assert discount_quality("stock", best_with(quality=80, analysts=None), {})[0] is True  # no coverage: not judged
    assert discount_quality("stock", best_with(quality=80, analysts=40), {})[1] == "analysts score 40, under 50"
    assert discount_quality("stock", best_with(), {}) == (False, "there is no quality data")
    assert discount_quality("etf", best_with(total=39.4), {}) == (
        False, "as an ETF with no fundamentals, its Best buys score is 39 (< 50)")
    assert discount_quality("etf", best_with(total=55), {})[0] is True
    assert discount_quality("etf", None, {})[0] is False


TREND_INPUTS = dict(price=110, ma50=100, ma200=90, atr=4, low_20d=95)


def test_choose_plan_prefers_trend_then_dip_then_discount():
    ok_trend = trend_plan("X", "Uptrend", **TREND_INPUTS)
    no_buy = trend_plan("X", "Downtrend", **TREND_INPUTS)
    dip = dip_plan("X", day_high=100.0, low_10d=97.1, atr=4.0, ma20=110.1)
    disc = discount_plan("X", price=75.0, high_52w=100.0, atr=3.0)
    assert choose_plan({"trend": ok_trend, "dip": dip, "discount": disc}) == {
        "style": "trend", "alternates": ["dip", "discount"]}
    assert choose_plan({"trend": no_buy, "dip": dip, "discount": disc}) == {"style": "dip", "alternates": ["discount"]}
    assert choose_plan({"trend": no_buy, "dip": None, "discount": disc}) == {"style": "discount", "alternates": []}
    weak = discount_plan("X", price=75.0, high_52w=100.0, atr=3.0, quality=(False, "no"))
    assert choose_plan({"trend": no_buy, "discount": weak}) == {"style": "trend", "alternates": []}
    assert choose_plan({}) == {"style": None, "alternates": []}
