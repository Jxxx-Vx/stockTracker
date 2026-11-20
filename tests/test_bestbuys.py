"""Best buys: each component from worked inputs, n/a parts, reweighting, and the combined ranking."""

import numpy as np
import pandas as pd
import pytest

from tracker.bestbuys import (
    analysts_part,
    best_picks,
    combine,
    component,
    linear,
    month_return,
    news_part,
    pe_ranks,
    quality_part,
    resilience_part,
    score_best,
    signed_pct,
    trend_part,
    value_part,
)
from tracker.scoring import TrendResult

REASON = "above 50- & 200-day · 6-mo +25% · beats Nasdaq by 12% · news positive (5)"


def row(symbol, total=80.0, price=100.0, sentiment=70.0, count=5, word="positive", reason=REASON):
    return TrendResult(symbol, "ranked", price=price, total=total, sentiment=sentiment, headline_count=count,
                       news_word=word, reason=reason)


def test_linear_clamps_and_runs_either_way():
    assert linear(1.1, 1.0, 3.0) == pytest.approx(95.0)
    assert linear(0.5, 1.0, 3.0) == 100.0 and linear(4.0, 1.0, 3.0) == 0.0
    assert linear(0.125, 0.25, 0.0) == pytest.approx(50.0)


def test_signed_pct_uses_a_true_minus():
    assert signed_pct(-0.034) == "−3.4%" and signed_pct(0.23, 0) == "+23%" and signed_pct(-0.0004) == "+0.0%"


def test_pe_ranks_cheaper_scores_higher_and_skips_losses():
    ranks = pe_ranks({"A": 10.0, "B": 20.0, "C": 30.0, "D": -5.0, "E": None})
    assert ranks == {"A": (100.0, 1, 3), "B": (50.0, 2, 3), "C": (0.0, 3, 3)}
    assert pe_ranks({"A": 12.0}) == {"A": (50.0, 1, 1)}
    tied = pe_ranks({"A": 10.0, "B": 10.0, "C": 30.0})
    assert tied["A"] == (75.0, 1, 3) and tied["B"] == (75.0, 1, 3)


def test_value_blends_pe_rank_and_peg():
    v = value_part(17.3, (75.0, 3, 17), 1.1)
    assert v["score"] == pytest.approx(85.0)  # 0.5 × 75 + 0.5 × 95
    assert v["reasons"] == ["Forward P/E 17.3 — 3rd cheapest of 17", "PEG 1.1"]


def test_value_skips_a_missing_part_and_is_na_without_both():
    assert value_part(None, None, 2.0)["score"] == pytest.approx(50.0)
    assert value_part(15.0, (40.0, 5, 9), None)["score"] == pytest.approx(40.0)
    negative = value_part(-20.0, None, -1.5)
    assert negative["score"] is None and negative["na"] == "no data"
    etf = value_part(None, None, None, etf=True)
    assert etf["score"] is None and etf["na"] == "no data (ETF)"


def test_quality_averages_the_parts_present():
    q = quality_part(0.20, 5e9, 125.0)
    assert q["score"] == pytest.approx((80 + 100 + 50) / 3)
    assert q["reasons"] == ["Profit margin 20.0%", "Free cash flow +$5.0B", "Debt/equity 125%"]
    assert quality_part(None, -3e8, None)["score"] == 0.0
    assert quality_part(None, -3e8, None)["reasons"] == ["Free cash flow −$300M"]
    assert quality_part(None, None, None)["score"] is None
    assert quality_part(0.3, 1.0, 10.0, etf=True)["na"] == "no data (ETF)"


def test_analysts_rating_and_upside():
    a = analysts_part(1.8, 54, 335.0, 268.0)
    assert a["score"] == pytest.approx(0.6 * 60 + 0.4 * 250 / 3)  # upside 25% of a full 30%
    assert a["reasons"] == ["Analysts: 1.8 (Buy) from 54, target $335 = +25% upside"]
    assert analysts_part(1.0, 10, None, 100.0)["score"] == pytest.approx(100.0)  # rating alone
    assert analysts_part(2.0, 10, 90.0, 100.0)["score"] == pytest.approx(0.6 * 50)  # downside scores 0


def test_analysts_needs_three_opinions():
    assert analysts_part(1.5, 2, 100.0, 90.0)["na"] == "only 2 analysts"
    assert analysts_part(None, None, None, 90.0)["na"] == "no analyst coverage"
    assert analysts_part(1.5, 30, 100.0, 90.0, etf=True)["na"] == "no data (ETF)"


def test_resilience_against_the_nasdaq():
    r = resilience_part(-0.001, -0.034, 0.05, 0.02)
    assert r["score"] == pytest.approx(0.6 * 100 + 0.4 * 60)
    assert r["reasons"] == ["Held up today: −0.1% vs Nasdaq −3.4%", "Past month: +5.0% vs Nasdaq +2.0%"]
    lagged = resilience_part(-0.02, 0.01, None, 0.02)
    assert lagged["score"] == 0.0 and lagged["reasons"] == ["Lagged today: −2.0% vs Nasdaq +1.0%"]
    assert resilience_part(None, None, None, None)["score"] is None
    level = resilience_part(0.0, 0.0, None, None)
    assert level["score"] == 50.0 and level["reasons"] == ["Level with the Nasdaq today: +0.0% vs Nasdaq +0.0%"]
    ahead = resilience_part(0.02, 0.01, None, None)
    assert ahead["reasons"] == ["Ahead of the Nasdaq today: +2.0% vs Nasdaq +1.0%"]


def test_trend_and_news_parts_reuse_the_trend_row():
    t = trend_part(row("A", total=88.0))
    assert t["score"] == 88.0
    assert t["reasons"] == ["Trend score 88: above 50- & 200-day", "6-mo +25% · beats Nasdaq by 12%"]
    n = news_part(row("A", sentiment=70.0))
    assert n["score"] == 70.0 and n["reasons"] == ["News positive: 5 headlines in 72 hours"]
    quiet = news_part(row("A", sentiment=50.0, count=1, word="little news"))
    assert quiet["reasons"] == ["Little news: 1 headline in 72 hours (neutral)"]


def test_combine_reweights_over_the_present_parts():
    parts = [
        component("trend", 80.0, ["t"]),
        component("value", 85.0, ["v"]),
        component("quality", None, []),
        component("analysts", 60.0, ["a"]),
        component("resilience", None, []),
        component("news", 50.0, ["n"]),
    ]
    best = combine(parts)
    assert best["total"] == pytest.approx((0.25 * 80 + 0.25 * 85 + 0.15 * 60 + 0.10 * 50) / 0.75)
    assert best["available"] == 4 and best["note"] == "Reweighted over the 4 parts with data"
    value = best["components"][1]
    assert value["weight"] == 0.25 and value["share"] == pytest.approx(1 / 3)
    assert value["points"] == pytest.approx(85 / 3)
    assert best["components"][2]["share"] is None and best["components"][2]["na"] == "no data"
    assert best["top"] == ["v", "t"]
    assert sum(c["points"] for c in best["components"] if c["points"] is not None) == pytest.approx(best["total"])


def test_combine_is_na_below_three_parts():
    parts = [component(key, None, []) for key in ("trend", "value", "quality", "analysts")]
    parts += [component("resilience", 70.0, ["r"]), component("news", 50.0, ["n"])]
    best = combine(parts)
    assert best["total"] is None and best["top"] == []
    assert best["note"] == "Only 2 of 6 parts have data: too few to score"


def test_score_best_ranks_value_among_stocks_and_leaves_etfs_na():
    rows = [row("CHEAP", total=30.0), row("RICH", total=90.0), row("FUND", total=60.0), row("LEV")]
    rows.append(TrendResult("NEW", "too_new", price=10.0))
    kinds = {"CHEAP": "stock", "RICH": "stock", "FUND": "etf", "LEV": "leveraged", "NEW": "stock"}
    funds = {
        "CHEAP": {"forward_pe": 12.0, "peg": 1.0, "profit_margin": 0.25, "free_cashflow": 1e9, "debt_to_equity": 50.0,
                  "rec_mean": 1.0, "analyst_count": 20.0, "target_mean": 130.0},
        "RICH": {"forward_pe": 40.0, "peg": 3.0, "profit_margin": 0.0, "free_cashflow": -1e9,
                 "debt_to_equity": 200.0, "rec_mean": 3.0, "analyst_count": 20.0, "target_mean": 100.0},
    }
    best = score_best(rows, kinds, funds, {"CHEAP": 100.0, "RICH": 100.0}, {"CHEAP": 0.0, "RICH": 0.0, "FUND": 0.0},
                      {}, 0.0, None)
    assert set(best) == {"CHEAP", "RICH", "FUND"}
    cheap = {c["key"]: c for c in best["CHEAP"]["components"]}
    assert cheap["value"]["score"] == 100.0 and cheap["value"]["reasons"][0] == "Forward P/E 12.0 — 1st cheapest of 2"
    assert cheap["quality"]["score"] == 100.0 and cheap["analysts"]["score"] == 100.0
    assert cheap["resilience"]["score"] == pytest.approx(50.0)
    assert best["CHEAP"]["total"] == pytest.approx(0.25 * 30 + 0.25 * 100 + 0.15 * 100 + 0.15 * 100 + 0.10 * 50
                                                   + 0.10 * 70)
    assert best["RICH"]["total"] == pytest.approx(0.25 * 90 + 0.10 * 50 + 0.10 * 70)
    fund = {c["key"]: c for c in best["FUND"]["components"]}
    assert [fund[k]["na"] for k in ("value", "quality", "analysts")] == ["no data (ETF)"] * 3
    assert best["FUND"]["total"] == pytest.approx((0.25 * 60 + 0.10 * 50 + 0.10 * 70) / 0.45)
    assert best_picks(best) == ["CHEAP", "FUND", "RICH"]
    assert best_picks(best | {"X": {"total": None}}, count=1) == ["CHEAP"]


def test_month_return_over_21_sessions():
    closes = pd.DataFrame({"adj_close": np.linspace(100, 120, 30)})
    assert month_return(closes) == pytest.approx(120 / closes["adj_close"].iloc[-22] - 1)
    assert month_return(closes.iloc[:10]) is None and month_return(None) is None
