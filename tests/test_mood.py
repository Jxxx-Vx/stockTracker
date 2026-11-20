from dataclasses import asdict

import pytest

from tests.series import daily_frame
from tracker.mood import (
    IndexState,
    Mood,
    benchmark_avg_return,
    classify_mood,
    index_state,
    market_mood,
    mood_line,
)

up, mid, low = IndexState(110, 100, 90), IndexState(95, 100, 90), IndexState(80, 100, 90)


def rising(bars=300):
    return [100 * 1.001**i for i in range(bars)]


def test_index_state_reads_the_averages():
    state = index_state(daily_frame(rising()))
    closes = rising()
    assert state.price == pytest.approx(closes[-1])
    assert state.ma50 == pytest.approx(sum(closes[-50:]) / 50)
    assert state.ma200 == pytest.approx(sum(closes[-200:]) / 200)
    assert state.above_50 and state.above_200
    assert not mid.above_50 and mid.above_200


def test_index_state_needs_200_closes():
    assert index_state(daily_frame(rising(199))) is None
    assert index_state(None) is None


def test_risk_on_needs_both_above_both_and_a_calm_vix():
    assert classify_mood(up, up, 19.9) == "Risk-on"
    assert classify_mood(up, up, 20.0) == "Mixed"
    assert classify_mood(up, mid, 15) == "Mixed"


def test_risk_off_when_both_below_the_50_day_or_vix_high():
    assert classify_mood(mid, low, 15) == "Risk-off"
    assert classify_mood(up, up, 25.0) == "Risk-off"
    assert classify_mood(up, up, 24.9) == "Mixed"


def test_mood_line():
    assert (
        mood_line("Risk-off", mid, low, 24.1, 1.3)
        == "Market: Risk-off · S&P below 50-day, above 200-day · Nasdaq below 50- & 200-day · VIX 24.1 ▲"
    )


def test_mood_line_index_wording_and_arrows():
    above_50_below_200 = IndexState(95, 90, 100)
    line = mood_line("Mixed", up, above_50_below_200, 18.0, -0.4)
    assert line == "Market: Mixed · S&P above 50- & 200-day · Nasdaq above 50-day, below 200-day · VIX 18.0 ▼"


def test_market_mood_from_frames():
    daily = {"SPY": daily_frame(rising()), "QQQ": daily_frame(rising()), "^VIX": daily_frame([15.0] * 300)}
    mood = market_mood(daily)
    assert mood.mood == "Risk-on"
    assert mood.vix == 15.0 and mood.vix_change == 0
    assert mood.line == "Market: Risk-on · S&P above 50- & 200-day · Nasdaq above 50- & 200-day · VIX 15.0"
    assert mood.spy == asdict(index_state(daily["SPY"])) and mood.qqq == asdict(index_state(daily["QQQ"]))


def test_market_mood_vix_change_uses_the_previous_close():
    vix = daily_frame([15.0] * 298 + [22.8, 24.1])
    mood = market_mood({"SPY": daily_frame(rising()), "QQQ": daily_frame(rising()), "^VIX": vix})
    assert mood.vix == 24.1 and mood.vix_change == pytest.approx(1.3)
    assert mood.mood == "Mixed" and mood.line.endswith("VIX 24.1 ▲")


def test_mood_unknown_when_a_benchmark_is_missing():
    full = {"SPY": daily_frame(rising()), "QQQ": daily_frame(rising()), "^VIX": daily_frame([15.0] * 300)}
    unknown = Mood("Unknown", "Market: no data")
    assert market_mood({"SPY": full["SPY"], "QQQ": full["QQQ"]}) == unknown
    assert market_mood(full | {"QQQ": daily_frame(rising(150))}) == unknown
    assert market_mood(full | {"^VIX": daily_frame([15.0])}) == unknown
    assert market_mood({}) == unknown


def test_benchmark_avg_return():
    expected = ((1.001**63 - 1) + (1.001**126 - 1)) / 2
    assert benchmark_avg_return(daily_frame(rising())) == pytest.approx(expected)
    assert benchmark_avg_return(daily_frame(rising(100))) is None
    assert benchmark_avg_return(None) is None
