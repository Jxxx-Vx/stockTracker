from datetime import date, datetime, time

import pandas as pd
import pytest

from tests.series import daily_frame, intraday_frame
from tracker.config import Ticker
from tracker.market import ET, PT
from tracker.scoring import (
    DayResult,
    atr_dollars,
    atr_pct,
    day_gate,
    day_gate_checks,
    day_picks,
    day_points,
    day_reason,
    day_score,
    fallback_rvol,
    relative_volume,
    score_day,
)

AGQ = Ticker("AGQ", "ProShares Ultra Silver", "leveraged", "silver price", ("silver",), "2× silver")

# Eleven consecutive NYSE sessions ending Thu 2026-11-19, and the Friday after.
SESSIONS = [date(2026, 11, d) for d in (5, 6, 9, 10, 11, 12, 13, 16, 17, 18, 19)]
THURSDAY = date(2026, 11, 19)
FRIDAY = date(2026, 11, 20)


def ticker(symbol, kind="stock"):
    return Ticker(symbol, f"{symbol} Inc", kind, symbol, (symbol,))


def daily_ending(last_day, closes, **kwargs):
    """A daily frame whose final bar falls on `last_day`."""
    start = pd.bdate_range(end=last_day, periods=len(closes))[0]
    return daily_frame(closes, start=start, **kwargs)


# --- Score and gate ------------------------------------------------------------


def test_day_score_agq_worked_example():
    assert day_score(0.031, 2.4, 0.045, True) == pytest.approx(75.7)


def test_day_score_direction_neutral():
    assert day_score(-0.031, 2.4, 0.045, True) == pytest.approx(75.7)


def test_day_score_caps():
    assert day_score(0.10, 5.0, 0.10, True) == 100


def test_day_score_without_rvol():
    assert day_score(0.031, None, 0.045, True) == pytest.approx(54.7)


def test_day_points_agq_worked_example():
    points = day_points(0.031, 2.4, 0.045, True)
    assert list(points) == ["move", "rvol", "range", "catalyst"]
    assert points == pytest.approx({"move": 21.7, "rvol": 21.0, "range": 18.0, "catalyst": 15.0})
    assert sum(points.values()) == day_score(0.031, 2.4, 0.045, True)


def test_day_points_unknown_rvol_and_no_news_earn_nothing():
    points = day_points(-0.031, None, 0.045, False)
    assert points["rvol"] == 0 and points["catalyst"] == 0 and points["move"] == pytest.approx(21.7)


def test_gate_quiet_agq_fails():
    assert not day_gate(0.01, 1.0, 0.045)


def test_gate_half_range_move_passes():
    assert day_gate(0.023, 1.0, 0.045)


def test_gate_volume_passes():
    assert day_gate(0.0, 1.5, 0.045)


def test_gate_checks_report_each_test():
    assert day_gate_checks(-0.023, 1.0, 0.045) == (True, False)
    assert day_gate_checks(0.0, 1.5, 0.045) == (False, True)
    assert day_gate_checks(0.0, None, 0.045) == (False, False)


# --- Range and relative volume -------------------------------------------------


def test_atr_pct_constant_range():
    daily = daily_frame([100] * 30, spread=0.04)
    day_after_last_bar = (daily.index[-1] + pd.offsets.BDay(1)).date()
    assert atr_pct(daily, before=day_after_last_bar) == pytest.approx(0.04)


def test_atr_dollars_constant_range():
    daily = daily_frame([100] * 30, spread=0.04)
    day_after_last_bar = (daily.index[-1] + pd.offsets.BDay(1)).date()
    assert atr_dollars(daily, before=day_after_last_bar) == pytest.approx(4.0)
    assert atr_dollars(daily, before=daily.index[-1].date()) == pytest.approx(4.0)  # today's bar is left out


def test_relative_volume_premarket():
    volumes = dict.fromkeys(SESSIONS[:-1], 100) | {THURSDAY: 250}
    intraday = intraday_frame(SESSIONS, volumes, until={THURSDAY: time(8, 0)})
    now = datetime(2026, 11, 19, 8, 0, tzinfo=ET)
    assert relative_volume(intraday, THURSDAY, now) == pytest.approx(2.5)


def test_relative_volume_none_when_no_volume_today():
    intraday = intraday_frame(SESSIONS[:-1], 100)
    now = datetime(2026, 11, 19, 8, 0, tzinfo=ET)
    assert relative_volume(intraday, THURSDAY, now) is None


def test_fallback_rvol():
    daily = daily_ending(THURSDAY, [100] * 21, volume=[100] * 20 + [300])
    assert fallback_rvol(daily, FRIDAY) == pytest.approx(3.0)


def test_fallback_rvol_nan_volume_is_none():
    daily = daily_ending(THURSDAY, [100] * 21, volume=[100] * 20 + [float("nan")])
    assert fallback_rvol(daily, FRIDAY) is None


def test_fallback_rvol_zero_volume_is_none():
    assert fallback_rvol(daily_ending(THURSDAY, [100] * 21, volume=[100] * 20 + [0]), FRIDAY) is None
    assert fallback_rvol(daily_ending(THURSDAY, [100] * 21, volume=[0] * 20 + [100]), FRIDAY) is None


# --- Scoring the watchlist -----------------------------------------------------


def test_score_day_illiquid():
    now = datetime(2026, 11, 19, 10, 0, tzinfo=ET)
    daily = {
        "THIN": daily_ending(date(2026, 11, 18), [10] * 30, volume=1000),
        "BUSY": daily_ending(date(2026, 11, 18), [100] * 30),
    }
    results = score_day([ticker("THIN"), ticker("BUSY")], daily, {}, {}, now)
    assert [r.symbol for r in results] == ["BUSY", "THIN"]
    thin = results[-1]
    assert thin.status == "illiquid"
    assert thin.score is None
    assert thin.price == 10
    assert thin not in day_picks(results)


def test_score_day_too_new():
    now = datetime(2026, 11, 19, 10, 0, tzinfo=ET)
    daily = {"NEW": daily_ending(date(2026, 11, 18), [100] * 10)}
    (result,) = score_day([ticker("NEW")], daily, {}, {}, now)
    assert result.status == "too_new"
    assert not result.passes_gate


def test_day_result_carries_atr_in_dollars():
    now = datetime(2026, 11, 19, 10, 0, tzinfo=ET)
    daily = {"XYZ": daily_ending(date(2026, 11, 18), [100] * 28 + [110, 120])}
    (r,) = score_day([ticker("XYZ")], daily, {}, {}, now)
    assert r.status == "ranked" and r.atr > 0
    assert r.atr == pytest.approx(r.atr_pct * 120)


def test_day_picks_top_three_by_score_and_gate():
    passing = [DayResult(s, "ranked", score=score, passes_gate=True) for s, score in zip("ABCDE", [40, 90, 10, 70, 60])]
    quiet = DayResult("Q", "ranked", score=95, passes_gate=False)
    assert [r.symbol for r in day_picks([quiet, *passing])] == ["B", "D", "E"]
    assert day_picks([quiet]) == []


def test_day_reason_premarket_leveraged():
    r = DayResult("AGQ", "ranked", move=0.031, rvol=2.4, atr_pct=0.045, catalyst=True)
    assert day_reason(r, AGQ, "pre") == "2× silver · ▲ +3.1% pre-mkt · RVOL 2.4× · moves ~4.5%/day · news"


def test_day_reason_fallback_rvol():
    r = DayResult("XYZ", "ranked", move=-0.012, rvol=1.8, atr_pct=0.03, rvol_from_yesterday=True)
    reason = day_reason(r, ticker("XYZ"), "regular")
    assert "RVOL 1.8× (yesterday)" in reason
    assert reason == "▼ -1.2% · RVOL 1.8× (yesterday) · moves ~3.0%/day"


def test_score_day_closed_uses_last_session():
    now = datetime(2026, 11, 21, 10, 0, tzinfo=PT)  # Saturday
    daily = {"XYZ": daily_ending(FRIDAY, [100] * 28 + [110, 120])}
    # Earlier sessions stop at noon (96 bars); Friday runs the full 192 bars.
    earlier = SESSIONS[1:]
    intraday = {
        "XYZ": intraday_frame([*earlier, FRIDAY], 100, close=123.0, until=dict.fromkeys(earlier, time(12, 0)))
    }
    (result,) = score_day([ticker("XYZ")], daily, intraday, {"XYZ": False}, now)
    assert result.status == "ranked"
    assert result.prev_close == 110
    assert result.price == 123.0
    assert result.move == pytest.approx(123 / 110 - 1)
    assert result.rvol == pytest.approx(2.0)
    assert not result.rvol_from_yesterday
    assert result.passes_gate
    assert result.score == pytest.approx(day_score(result.move, 2.0, result.atr_pct, False))
    assert result.reason == f"▲ +11.8% · RVOL 2.0× · moves ~{result.atr_pct:.1%}/day"
