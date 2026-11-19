from datetime import date

import pytest

from tests.series import daily_frame
from tracker.config import Ticker
from tracker.scoring import (
    TrendResult,
    momentum_percentiles,
    score_trend,
    sentiment_component,
    sentiment_word,
    trend_component,
    trend_flags,
    trend_picks,
    trend_reason,
    trend_total,
)

TODAY = date(2026, 11, 19)


def ticker(symbol, kind="stock"):
    return Ticker(symbol, f"{symbol} Inc", kind, symbol, (symbol,))


def rising(rate, bars=300):
    return [50 * (1 + rate) ** i for i in range(bars)]


def test_trend_component_worked_example():
    assert trend_component(100, 95, 85) == pytest.approx(97.06, abs=0.01)


def test_trend_component_nvidia_case():
    assert trend_component(160, 185, 175) == 25


def test_trend_component_caps_distance():
    assert trend_component(150, 120, 100) == 100


def test_momentum_rank_14_of_18():
    p = momentum_percentiles({f"T{i}": i / 100 for i in range(1, 19)})
    assert p["T14"] == pytest.approx(76.47, abs=0.01) and p["T1"] == 0 and p["T18"] == 100


def test_momentum_single_name():
    assert momentum_percentiles({"A": 0.1}) == {"A": 50.0}


def test_momentum_ties_share_the_average_rank():
    assert momentum_percentiles({"A": 0.1, "B": 0.1, "C": 0.3}) == {"A": 25.0, "B": 25.0, "C": 100.0}


def test_sentiment_component():
    assert sentiment_component([0.24] * 9) == pytest.approx(62)


def test_sentiment_needs_three_headlines():
    assert sentiment_component([0.9, 0.9]) == 50


def test_sentiment_word():
    assert sentiment_word([0.24] * 9) == "positive"
    assert sentiment_word([-0.5, -0.4, -0.3]) == "negative"
    assert sentiment_word([0.5, -0.5, 0.05]) == "mixed"
    assert sentiment_word([0.9, 0.9]) == "little news"


def test_worked_example_total():
    assert trend_total(97.06, 76.47, 62) == pytest.approx(81.81, abs=0.01)


def test_reason_worked_example():
    r = TrendResult("X", "ranked", price=100, ma50=95, ma200=85, ret_6m=0.20, headline_count=9, news_word="positive")
    assert trend_reason(r) == "above 50- & 200-day · 6-mo +20% · news positive (9)"


def test_reason_below_200():
    r = TrendResult("X", "ranked", price=160, ma50=185, ma200=175, ret_6m=-0.10)
    assert trend_reason(r) == "below 200-day · 6-mo -10% · little news"


def test_reason_above_200_below_50():
    r = TrendResult("X", "ranked", price=180, ma50=185, ma200=175, ret_6m=0.05, headline_count=4, news_word="mixed")
    assert trend_reason(r) == "above 200-day, below 50-day · 6-mo +5% · news mixed (4)"


def test_flags():
    assert trend_flags(100, 95, date(2026, 11, 24), date(2026, 11, 19)) == ["earnings in 5 days"]
    assert trend_flags(120, 100, None, date(2026, 11, 19)) == ["extended: 20% above 50-day"]


def test_earnings_flag_wording_and_window():
    assert trend_flags(100, 95, TODAY, TODAY) == ["earnings today"]
    assert trend_flags(100, 95, date(2026, 11, 20), TODAY) == ["earnings in 1 day"]
    assert trend_flags(100, 95, date(2026, 11, 26), TODAY) == ["earnings in 7 days"]
    assert trend_flags(100, 95, date(2026, 11, 27), TODAY) == []
    assert trend_flags(100, 95, date(2026, 11, 18), TODAY) == []


def test_score_trend_statuses_and_gate():
    crashed = [100.0] * 279 + [100 - 25 * (i + 1) / 21 for i in range(21)]  # flat, then -25% in 21 days
    tickers = [ticker("RISE"), ticker("CRASH"), ticker("YOUNG"), ticker("LEV", "leveraged")]
    daily = {
        "RISE": daily_frame(rising(0.003)),
        "CRASH": daily_frame(crashed),
        "YOUNG": daily_frame(rising(0.003, bars=150)),
        "LEV": daily_frame(rising(0.003)),
    }
    res = {r.symbol: r for r in score_trend(tickers, daily, {}, {}, date(2026, 11, 19))}
    assert res["RISE"].status == "ranked" and res["RISE"].passes_gate and res["RISE"].trend == 100
    assert res["CRASH"].status == "ranked" and not res["CRASH"].passes_gate
    assert res["YOUNG"].status == "too_new" and res["LEV"].status == "leveraged"
    assert [r.symbol for r in trend_picks(list(res.values()))] == ["RISE"]
    assert res["RISE"].momentum == 100 and res["CRASH"].momentum == 0
    assert res["LEV"].price == pytest.approx(daily["LEV"]["adj_close"].iloc[-1])
    assert res["LEV"].total is None and not res["LEV"].passes_gate
    assert res["YOUNG"].total is None and not res["YOUNG"].passes_gate


def test_score_trend_sorts_ranked_first_by_total():
    tickers = [ticker("LEV", "leveraged"), ticker("SLOW"), ticker("FAST")]
    daily = {"LEV": daily_frame(rising(0.003)), "SLOW": daily_frame(rising(0.001)), "FAST": daily_frame(rising(0.003))}
    assert [r.symbol for r in score_trend(tickers, daily, {}, {}, TODAY)] == ["FAST", "SLOW", "LEV"]


def test_score_trend_fills_news_flags_and_reason():
    tickers = [ticker("RISE"), ticker("QUIET")]
    daily = {"RISE": daily_frame(rising(0.008)), "QUIET": daily_frame(rising(0.001))}
    results = score_trend(tickers, daily, {"RISE": [0.24] * 9}, {"RISE": date(2026, 11, 24)}, TODAY)
    res = {r.symbol: r for r in results}
    rise, quiet = res["RISE"], res["QUIET"]
    assert rise.sentiment == pytest.approx(62) and rise.headline_count == 9 and rise.news_word == "positive"
    assert rise.total == pytest.approx(0.4 * 100 + 0.4 * 100 + 0.2 * 62)
    assert rise.flags[0] == "earnings in 5 days" and rise.flags[1].startswith("extended: ")
    assert rise.reason == trend_reason(rise) and rise.reason.endswith("news positive (9)")
    assert quiet.sentiment == 50 and quiet.headline_count == 0 and quiet.news_word == "little news"
    assert quiet.flags == [] and quiet.reason.endswith("little news")


def test_trend_picks_caps_at_five():
    rates = {f"S{i}": i / 1000 for i in range(1, 8)}  # 7 rising series with different slopes
    tickers = [ticker(symbol) for symbol in rates]
    daily = {symbol: daily_frame(rising(rate)) for symbol, rate in rates.items()}
    picks = trend_picks(score_trend(tickers, daily, {}, {}, TODAY))
    assert [r.symbol for r in picks] == ["S7", "S6", "S5", "S4", "S3"]
    assert [r.total for r in picks] == sorted((r.total for r in picks), reverse=True)


def test_missing_daily_is_no_data():
    (result,) = score_trend([ticker("GONE")], {}, {}, {}, TODAY)
    assert result.status == "no_data" and result.reason == "no data"
    assert result.price is None and not result.passes_gate
