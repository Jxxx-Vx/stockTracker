import pytest

from tracker.dips import CHECK_LABELS, DIP_TAG, dip_picks, dip_result, score_dips
from tracker.scoring import TrendResult

DIPX = dict(
    price=99.0,
    ma50=106.0,
    ma200=110.0,
    ma200_prev=108.0,
    atr=4.0,
    rsi=25.0,
    sentiment=60.0,
    news_word="positive",
    last_close=98.5,
    prior_close=97.0,
)


def dipx(**changes):
    return dip_result("DIPX", **DIPX | changes)


def oks(r):
    return [c["ok"] for c in r.checks]


def test_worked_example_qualifies_with_54():
    r = dip_result("DIPX", **DIPX)
    assert r.qualifies is True and r.score == pytest.approx(54)
    assert r.points == pytest.approx({"oversold": 20, "long_term": 10, "news": 9, "bounce": 15})
    assert [c["label"] for c in r.checks] == list(CHECK_LABELS)
    assert [c["text"] for c in r.checks] == [
        "RSI 25.0 ≤ 35 and price $99.00 ≤ $100.00, the 50-day $106.00 − 1.5 × ATR $4.00",
        "200-day rising ($110.00 vs $108.00 20 sessions ago) · price 90.0% of it (needs 85%)",
        "news tone: positive",
        "last close $98.50 vs $97.00 before it",
    ]
    assert r.reason == "RSI 25 · -7% vs 50-day · -10% vs 200-day · bounced"
    assert r.rsi == 25.0 and DIP_TAG == "against the trend"


def test_limits_are_inclusive():
    assert dipx(rsi=35.0, price=100.0).qualifies is True
    r = dipx(rsi=35.01)
    assert r.qualifies is False and oks(r) == [False, True, True, True]


def test_oversold_fails_when_not_stretched_below_the_50_day():
    r = dipx(price=100.5)
    assert oks(r)[0] is False and r.checks[0]["text"].startswith("RSI 25.0 ≤ 35 and price $100.50 > $100.00")


def test_long_term_by_price_alone():
    base = dict(ma200_prev=None, ma200=100.0, ma50=200.0, atr=4.0)
    r = dipx(**base, price=85.0)
    assert oks(r)[1] is True
    assert r.checks[1]["text"] == "200-day not rising (no reading 20 sessions ago) · price 85.0% of it (needs 85%)"
    r = dipx(**base, price=84.0)
    assert oks(r)[1] is False and r.points["long_term"] == 0 and r.qualifies is False


def test_falling_200_day_says_not_rising():
    r = dipx(ma200_prev=112.0)
    assert r.checks[1]["text"].startswith("200-day not rising ($110.00 vs $112.00 20 sessions ago)")
    assert oks(r)[1] is True  # price is still 90% of it


def test_negative_news_fails_but_still_scores():
    r = dipx(news_word="negative", sentiment=20.0)
    assert r.qualifies is False and oks(r)[2] is False
    assert r.points["news"] == pytest.approx(3) and r.score == pytest.approx(20 + 10 + 3 + 15)


def test_no_bounce():
    r = dipx(last_close=97.0, prior_close=97.0)
    assert oks(r)[3] is False and r.points["bounce"] == 0 and r.qualifies is False
    assert r.reason.endswith("· no bounce yet")
    r = dipx(last_close=None)
    assert r.checks[3] == {"label": "Bounce", "ok": False, "text": "not enough completed closes"}


def test_oversold_points_are_capped():
    assert dipx(rsi=5.0).points["oversold"] == 40
    r = dipx(rsi=40.0)
    assert r.points["oversold"] == 0 and oks(r)[0] is False


def test_missing_input_gives_no_reading():
    for missing in ({"rsi": None}, {"atr": float("nan")}, {"ma200": float("inf")}):
        r = dipx(**missing)
        assert r.qualifies is False and r.score is None and r.points == {}
        assert r.reason == "not enough data for a dip reading"
        assert r.checks == [{"label": label, "ok": False, "text": "no reading"} for label in CHECK_LABELS]


def ranked(symbol, **changes):
    fields = DIPX | changes
    return TrendResult(symbol, "ranked", **{k: v for k, v in fields.items()})


def test_score_dips_skips_unranked_and_orders_qualifiers_first():
    rows = [
        ranked("OTHER", rsi=10.0, news_word="negative", sentiment=100.0),  # scores more but fails the news check
        TrendResult("LEV", "leveraged", price=99.0),
        ranked("DIPX"),
        TrendResult("YOUNG", "too_new", price=99.0),
    ]
    results = score_dips(rows)
    assert [r.symbol for r in results] == ["DIPX", "OTHER"]
    assert results[0].score == pytest.approx(54) and results[1].score > 54 and not results[1].qualifies


def test_score_dips_puts_missing_scores_last():
    rows = [
        ranked("NODATA", rsi=None),
        ranked("LOW", rsi=34.0, last_close=90.0),
        ranked("HIGH", rsi=5.0, last_close=90.0),
    ]
    assert [r.symbol for r in score_dips(rows)] == ["HIGH", "LOW", "NODATA"]


def test_dip_picks_are_the_top_five_qualifiers():
    rows = [ranked(f"Q{i}", rsi=25.0 - i / 2) for i in range(7)]  # scores 54, 55 ... 60: lower RSI scores more
    big = ranked("BIG", rsi=5.0, ma200=99.0 / 0.975, sentiment=100.0, news_word="negative")  # 95, not qualifying
    rows.append(big)
    picks = dip_picks(score_dips(rows))
    assert [r.symbol for r in picks] == ["Q6", "Q5", "Q4", "Q3", "Q2"]
    assert [r.score for r in picks] == pytest.approx([60, 59, 58, 57, 56])
    assert dip_result("BIG", **{k: getattr(big, k) for k in DIPX}).score == pytest.approx(95)


DROP = {"date": "2026-11-20", "days_ago": 0, "pct": -0.236, "atr_multiple": -4.5}


def test_a_sharp_drop_passes_without_being_oversold():
    r = dipx(rsi=45.0, price=104.0, drop=DROP)
    assert oks(r) == [True, True, True, True] and r.qualifies is True and r.drop == DROP
    assert r.checks[0]["label"] == "Sharp drop or oversold"
    assert r.checks[0]["text"].startswith("fell 23.6% (4.5 × ATR) in 5 sessions, to today (needs 3 × ATR or 12%) · RSI 45.0 >")
    assert r.points["oversold"] == pytest.approx(40 * 2.5 / 3)
    assert r.reason.startswith("-24% in 5 days · RSI 45")


def test_a_drop_some_sessions_ago_says_when():
    r = dipx(rsi=45.0, drop=DROP | {"days_ago": 3})
    assert "to 3 sessions ago" in r.checks[0]["text"]
    assert dipx(rsi=45.0, drop=DROP | {"days_ago": 1}).checks[0]["text"].count("1 session ago") == 1


def test_no_drop_and_not_oversold_fails_the_first_check():
    r = dipx(rsi=45.0, drop=None)
    assert oks(r)[0] is False and r.qualifies is False
