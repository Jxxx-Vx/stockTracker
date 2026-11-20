"""Regime sizing: the mood's risk factor and reward:risk minimum, the volatility label from ATR(14) as a percent of
the price, the risk per trade they make together with its log line, and the snapshot's volatility map."""

import json
from datetime import date

import pytest

from tests.series import daily_frame
from tests.test_fetch import build
from tracker.config import REGIME_MIN_REWARD_RISK, REGIME_RISK_FACTORS, VOLATILITY_RISK_FACTORS
from tracker.regime import (
    min_reward_risk,
    mood_factor,
    mood_of,
    risk_scale,
    volatility,
    volatility_label,
    volatility_map,
    volatility_of,
)

DAY = date(2025, 3, 3)  # after the 40 business days daily_frame starts from 2025-01-02


def test_the_moods_risk_factors():
    assert REGIME_RISK_FACTORS == {"Risk-on": 1.0, "Mixed": 0.6, "Risk-off": 0.4}
    assert [mood_factor(m) for m in ("Risk-on", "Mixed", "Risk-off", "Unknown")] == [1.0, 0.6, 0.4, 1.0]


def test_mixed_and_risk_off_ask_for_a_better_reward_to_risk():
    assert [min_reward_risk(m) for m in ("Risk-on", "Mixed", "Risk-off", "Unknown")] == [1.5, 1.75, 2.0, 1.5]
    assert REGIME_MIN_REWARD_RISK["Risk-on"] < REGIME_MIN_REWARD_RISK["Mixed"] < REGIME_MIN_REWARD_RISK["Risk-off"]


def test_mood_of_reads_the_adjusted_mood():
    assert mood_of({"mood": {"mood": "Mixed", "base_mood": "Risk-on"}}) == "Mixed"
    assert mood_of({}) == mood_of({"mood": None}) == mood_of({"mood": {"mood": ""}}) == "Unknown"


@pytest.mark.parametrize("fraction, label", [
    (0.005, "Low"), (0.0149, "Low"), (0.015, "Normal"), (0.0349, "Normal"), (0.035, "High"), (0.0599, "High"),
    (0.06, "Extreme"), (0.25, "Extreme"),
])
def test_volatility_labels(fraction, label):
    assert volatility_label(fraction) == label


@pytest.mark.parametrize("bad", [None, 0, -0.02, float("nan"), float("inf"), "2%", True])
def test_no_label_without_a_usable_range(bad):
    assert volatility_label(bad) is None and volatility(bad) is None


def test_high_and_extreme_scale_the_risk_down():
    assert VOLATILITY_RISK_FACTORS == {"Low": 1.0, "Normal": 1.0, "High": 0.7, "Extreme": 0.4}
    assert volatility(0.042) == {"atr_pct": 0.042, "label": "High", "factor": 0.7}


def test_volatility_from_daily_bars():
    # every bar's high-low range is 4% of a flat $100 close: ATR(14) is $4, 4% of the price
    vol = volatility_of(daily_frame([100.0] * 40, spread=0.04), DAY)
    assert vol["label"] == "High" and vol["atr_pct"] == pytest.approx(0.04)
    assert volatility_of(daily_frame([100.0] * 40, spread=0.01), DAY)["label"] == "Low"


def test_volatility_needs_fifteen_completed_bars():
    assert volatility_of(daily_frame([100.0] * 14), DAY) is None
    assert volatility_of(daily_frame([100.0] * 15), DAY) is not None
    assert volatility_of(None, DAY) is None
    # bars on or after the session being traded don't count
    assert volatility_of(daily_frame([100.0] * 40), date(2025, 1, 10)) is None


def test_volatility_map_leaves_out_what_it_cannot_label():
    daily = {"AAA": daily_frame([100.0] * 40, spread=0.07), "NEW": daily_frame([100.0] * 5)}
    assert volatility_map(daily, ["AAA", "NEW", "GONE"], DAY) == {
        "AAA": {"atr_pct": pytest.approx(0.07), "label": "Extreme", "factor": 0.4}
    }


def _meta(mood, vol=None):
    return {"mood": {"mood": mood}, "volatility": {"AAA": vol} if vol else {}}


def test_risk_scale_multiplies_the_mood_and_the_volatility():
    scale = risk_scale(_meta("Mixed", volatility(0.042)), "AAA", 0.15)
    assert scale.fraction == pytest.approx(0.063) and scale.mood_factor == 0.6
    assert scale.line == (
        "Mixed market: risk 0.6× · volatility High (ATR 4.2% of the price): risk 0.7× → 15% × 0.42 = 6.3% risk per trade"
    )


def test_risk_on_and_normal_volatility_keep_the_risk():
    scale = risk_scale(_meta("Risk-on", volatility(0.02)), "AAA", 0.15)
    assert scale.fraction == 0.15
    assert scale.line == "Risk-on market: risk 1.0× · volatility Normal (ATR 2.0% of the price): risk 1.0× → 15% risk per trade"


def test_risk_off_on_a_dip_and_an_unknown_ticker():
    scale = risk_scale(_meta("Risk-off"), "AAA", 0.075)
    assert scale.fraction == pytest.approx(0.03) and scale.volatility is None
    assert scale.line == "Risk-off market: risk 0.4× · volatility unknown: risk 1.0× → 7.5% × 0.4 = 3% risk per trade"


def test_an_unknown_mood_leaves_the_risk_alone():
    scale = risk_scale({}, "AAA", 0.15)
    assert scale.fraction == 0.15 and scale.line.startswith("Market mood unknown: risk 1.0×")


def test_a_malformed_volatility_entry_counts_as_unknown():
    assert risk_scale({"mood": {"mood": "Mixed"}, "volatility": {"AAA": {"label": "Huge"}}}, "AAA", 0.15).volatility is None


def test_the_snapshot_carries_each_tickers_volatility(home):
    meta, _, _ = build()
    vol = meta["volatility"]
    assert set(vol) <= {"UPCO", "DOWNCO", "NEWCO", "LEVX"} and vol
    assert all(v["label"] in VOLATILITY_RISK_FACTORS and v["atr_pct"] > 0 for v in vol.values())
    json.dumps(meta, allow_nan=False)


def test_dip_buys_start_from_their_own_lower_minimum():
    assert [min_reward_risk(m, "dip") for m in ("Risk-on", "Mixed", "Risk-off", "Unknown")] == [1.25, 1.5, 1.75, 1.25]
    assert min_reward_risk("Mixed", "day") == 1.75
