from datetime import date, timedelta

import pytest

from tests.series import daily_frame
from tracker.config import Ticker
from tracker.scoring import (
    drop_high,
    highs,
    sharp_drop,
    TrendResult,
    momentum_percentiles,
    momentum_ranks,
    rsi_wilder,
    score_trend,
    sentiment_component,
    sentiment_word,
    strength_component,
    trend_checks,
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


def test_trend_checks_worked_example():
    checks = trend_checks(100, 95, 85)
    assert [(label, points, most) for label, points, most in checks[:3]] == [
        ("Price above the 50-day", 25, 25),
        ("Price above the 200-day", 25, 25),
        ("50-day above the 200-day", 25, 25),
    ]
    label, points, most = checks[3]
    assert label == "Distance above the 200-day" and points == pytest.approx(22.06, abs=0.01) and most == 25
    assert sum(points for _, points, _ in checks) == trend_component(100, 95, 85)


def test_trend_checks_failed_checks_earn_nothing():
    assert [points for _, points, _ in trend_checks(160, 185, 175)] == [0, 0, 25, 0]


def test_momentum_rank_14_of_18():
    p = momentum_percentiles({f"T{i}": i / 100 for i in range(1, 19)})
    assert p["T14"] == pytest.approx(76.47, abs=0.01) and p["T1"] == 0 and p["T18"] == 100


def test_momentum_single_name():
    assert momentum_percentiles({"A": 0.1}) == {"A": 50.0}


def test_momentum_ties_share_the_average_rank():
    assert momentum_percentiles({"A": 0.1, "B": 0.1, "C": 0.3}) == {"A": 25.0, "B": 25.0, "C": 100.0}


def test_momentum_rank_counts_from_the_best():
    ranks = momentum_ranks({f"T{i}": i / 100 for i in range(1, 19)})
    assert ranks["T18"] == 1 and ranks["T14"] == 5 and ranks["T1"] == 18


def test_momentum_rank_ties_share_the_better_place():
    assert momentum_ranks({"A": 0.1, "B": 0.1, "C": 0.3}) == {"C": 1, "A": 2, "B": 2}
    assert momentum_ranks({}) == {}


def test_sentiment_component():
    assert sentiment_component([0.24] * 9) == pytest.approx(62)


def test_sentiment_needs_three_headlines():
    assert sentiment_component([0.9, 0.9]) == 50


def test_sentiment_word():
    assert sentiment_word([0.24] * 9) == "positive"
    assert sentiment_word([-0.5, -0.4, -0.3]) == "negative"
    assert sentiment_word([0.5, -0.5, 0.05]) == "mixed"
    assert sentiment_word([0.9, 0.9]) == "little news"


def test_strength_worked_example():
    assert strength_component(0.16, 0.04) == pytest.approx(80)


def test_strength_limits():
    assert strength_component(0.30, 0.04) == 100
    assert strength_component(0.04, 0.04) == 50
    assert strength_component(-0.20, 0.04) == 0


def test_strength_is_neutral_without_a_benchmark():
    assert strength_component(0.16, None) == 50


def test_worked_example_total():
    assert trend_total(97.06, 76.47, 80, 62) == pytest.approx(81.31, abs=0.01)


def test_reason_worked_example():
    r = TrendResult("X", "ranked", price=100, ma50=95, ma200=85, ret_6m=0.20, headline_count=9, news_word="positive")
    assert trend_reason(r) == "above 50- & 200-day · 6-mo +20% · news positive (9)"


def test_reason_names_the_gap_to_nasdaq():
    r = TrendResult(
        "X", "ranked", price=100, ma50=95, ma200=85, ret_6m=0.20, headline_count=9, news_word="positive", excess=0.12
    )
    assert trend_reason(r) == "above 50- & 200-day · 6-mo +20% · beats Nasdaq by 12% · news positive (9)"
    r.excess = -0.05
    assert "trails Nasdaq by 5%" in trend_reason(r)
    r.excess = 0.004
    assert "matches Nasdaq" in trend_reason(r)
    r.excess = -0.004
    assert "matches Nasdaq" in trend_reason(r)
    r.excess = None
    assert "Nasdaq" not in trend_reason(r)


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
    assert rise.total == pytest.approx(0.35 * 100 + 0.30 * 100 + 0.15 * 50 + 0.20 * 62)  # no benchmark: strength 50
    assert rise.flags[0] == "earnings in 5 days" and rise.flags[1].startswith("extended: ")
    assert rise.reason == trend_reason(rise) and rise.reason.endswith("news positive (9)")
    assert quiet.sentiment == 50 and quiet.headline_count == 0 and quiet.news_word == "little news"
    assert quiet.flags == [] and quiet.reason.endswith("little news")


def test_score_trend_fills_setup_strength_and_levels():
    crashed = [100.0] * 279 + [100 - 25 * (i + 1) / 21 for i in range(21)]  # flat, then -25% in 21 days
    daily = {"RISE": daily_frame(rising(0.003)), "CRASH": daily_frame(crashed)}
    res = {r.symbol: r for r in score_trend([ticker("RISE"), ticker("CRASH")], daily, {}, {}, TODAY, bench_avg=0.0)}
    rise, crash = res["RISE"], res["CRASH"]
    last_close = daily["RISE"]["close"].iloc[-1]
    assert rise.setup == "Uptrend" and rise.strength == 100
    assert rise.avg_return == pytest.approx((rise.ret_3m + rise.ret_6m) / 2)
    assert rise.bench_avg == 0.0 and rise.excess == rise.avg_return
    assert rise.atr == pytest.approx(0.02 * last_close, rel=0.05)
    assert rise.low_20d < rise.price and rise.ma50_prev < rise.ma50
    assert rise.ma50_prev == pytest.approx(daily["RISE"]["adj_close"].iloc[-60:-10].mean())
    assert rise.low_20d == pytest.approx(daily["RISE"]["low"].iloc[-20:].min())
    assert "beats Nasdaq by" in rise.reason
    assert crash.setup == "Downtrend"
    assert rise.total == pytest.approx(trend_total(rise.trend, rise.momentum, rise.strength, rise.sentiment))


def test_score_trend_levels_use_bars_before_today():
    frame = daily_frame(rising(0.003))
    today = frame.index[-1].date()  # the last bar is today's, still forming
    (r,) = score_trend([ticker("RISE")], {"RISE": frame}, {}, {}, today)
    assert r.low_20d == pytest.approx(frame["low"].iloc[-21:-1].min())
    assert r.price == pytest.approx(frame["adj_close"].iloc[-1])


def test_score_trend_without_benchmark_uses_neutral_strength():
    (r,) = score_trend([ticker("RISE")], {"RISE": daily_frame(rising(0.003))}, {}, {}, TODAY)
    assert r.strength == 50 and r.excess is None and r.bench_avg is None
    assert r.avg_return is not None and "Nasdaq" not in r.reason


def test_unranked_results_keep_the_defaults():
    tickers = [ticker("YOUNG"), ticker("LEV", "leveraged")]
    daily = {"YOUNG": daily_frame(rising(0.003, bars=150)), "LEV": daily_frame(rising(0.003))}
    for r in score_trend(tickers, daily, {}, {}, TODAY, bench_avg=0.0):
        assert (r.setup, r.strength, r.excess, r.bench_avg, r.avg_return, r.atr) == ("", 50.0, None, None, None, None)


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


# --- Dip inputs (A21) -----------------------------------------------------------

ZIGZAG = [100, 102, 101, 103, 102, 104, 103, 105, 104, 106, 105, 107, 106, 108, 107]


def test_rsi_wilder_first_average():
    assert rsi_wilder(ZIGZAG) == pytest.approx(200 / 3)  # gains 1.0, losses 0.5


def test_rsi_wilder_smooths_later_changes():
    assert rsi_wilder(ZIGZAG + [104]) == pytest.approx(520 / 9)  # 13/14 vs 9.5/14


def test_rsi_wilder_edges():
    assert rsi_wilder(ZIGZAG[:14]) is None
    assert rsi_wilder(list(range(100, 115))) == 100.0 and rsi_wilder([100.0] * 15) == 50.0


def test_rsi_wilder_takes_a_series():
    assert rsi_wilder(daily_frame(ZIGZAG)["adj_close"]) == pytest.approx(200 / 3)


DIP_FRAME = daily_frame([100.0] * 229 + [101.0])


def test_trend_result_carries_dip_inputs():
    today = DIP_FRAME.index[-1].date() + timedelta(days=1)
    (r,) = score_trend([ticker("DIP")], {"DIP": DIP_FRAME}, {}, {}, today)
    assert r.status == "ranked"
    assert r.ma20 == pytest.approx(100.05) and r.ma200_prev == pytest.approx(100.0)
    assert r.low_10d == pytest.approx(99.0)
    assert (r.last_close, r.prior_close) == (101.0, 100.0)
    assert r.rsi == 100.0


def test_todays_bar_is_not_a_completed_close():
    today = DIP_FRAME.index[-1].date()
    (r,) = score_trend([ticker("DIP")], {"DIP": DIP_FRAME}, {}, {}, today)
    assert (r.last_close, r.prior_close) == (100.0, 100.0)
    assert r.low_10d == pytest.approx(99.0) and r.rsi == 100.0  # today's bar still counts for these


def test_ten_day_low_includes_todays_bar():
    frame = daily_frame([100.0] * 229 + [90.0])
    (r,) = score_trend([ticker("DIP")], {"DIP": frame}, {}, {}, frame.index[-1].date())
    assert r.low_10d == pytest.approx(89.1)


def test_short_history_has_no_200_day_reading_20_sessions_ago():
    (r,) = score_trend([ticker("DIP")], {"DIP": daily_frame([100.0] * 210)}, {}, {}, TODAY)
    assert r.status == "ranked" and r.ma200_prev is None and r.ma20 == pytest.approx(100.0)


def test_unranked_rows_have_no_dip_inputs():
    tickers = [ticker("YOUNG"), ticker("LEV", "leveraged")]
    daily = {"YOUNG": daily_frame(rising(0.003, bars=150)), "LEV": daily_frame(rising(0.003))}
    for r in score_trend(tickers, daily, {}, {}, TODAY):
        assert (r.rsi, r.ma20, r.ma200_prev, r.low_10d, r.last_close, r.prior_close) == (None,) * 6


# --- Rebound and discount inputs ------------------------------------------------------------------


def test_highs_are_the_52_week_and_the_highest_held():
    closes = [150.0] + [100.0] * 260 + [120.0] * 20 + [90.0]
    (r,) = score_trend([ticker("HI")], {"HI": daily_frame(closes)}, {}, {}, TODAY)
    assert r.high_52w == pytest.approx(121.2)  # 120 × 1.01, inside the last 252 bars
    assert r.high_all == pytest.approx(151.5) and r.high_all_date == daily_frame(closes).index[0].date().isoformat()


def test_highs_use_the_adjusted_scale():
    frame = daily_frame([100.0] * 230)
    frame["adj_close"] = frame["close"] * 0.9  # a dividend-adjusted history
    assert highs(frame)["high_52w"] == pytest.approx(101.0 * 0.9)


def test_sharp_drop_by_atr_or_percent():
    flat = [100.0] * 30
    assert sharp_drop(daily_frame(flat)) is None
    # a 2% range is ATR $2: a fall of $8 in five days is 4 ATRs (8%, under the 12% line)
    found = sharp_drop(daily_frame(flat + [98.0, 96.0, 94.0, 93.0, 92.0]))
    assert found["days_ago"] == 0 and found["pct"] == pytest.approx(-0.08) and found["atr_multiple"] < -3
    # a slow 13% slide on a wide range still counts by percent
    wide = daily_frame(flat + [97.0, 94.0, 91.0, 89.0, 87.0], spread=0.30)
    assert sharp_drop(wide)["pct"] == pytest.approx(-0.13)


def test_sharp_drop_stays_armed_for_five_sessions():
    fall = [100.0] * 30 + [96.0, 92.0, 88.0, 85.0, 84.0]
    assert sharp_drop(daily_frame(fall + [85.0] * 5))["days_ago"] == 5
    assert sharp_drop(daily_frame(fall + [85.0] * 6 + [86.0] * 10)) is None


def test_drop_high_is_where_the_fall_started():
    closes = [100.0] * 30 + [110.0, 108.0, 104.0, 99.0, 95.0, 96.0]
    assert drop_high(daily_frame(closes)) == pytest.approx(111.1)  # the 110 bar's high, before the 95 low
