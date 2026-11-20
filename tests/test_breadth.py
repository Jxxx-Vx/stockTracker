"""Market breadth: each metric from synthetic closes, the point rule, the header line and missing symbols."""

import json

import pytest

from tests.series import daily_frame
from tracker.breadth import (
    above_ma,
    breadth_label,
    day_change,
    market_breadth,
    participation,
    relative_points,
    relative_return,
    sector_points,
    sectors,
    term_points,
    term_structure,
    vix_points,
    vix_trend,
)
from tracker.config import BREADTH_SECTORS

FLAT = [100.0] * 60


def last(value: float, base: float = 100.0, bars: int = 60) -> list[float]:
    """`bars` closes at `base`, the last one at `value`."""
    return [base] * (bars - 1) + [value]


def scenario(rsp: float, iwm: float, rising: int, vix: list[float], vix9d: float, vix3m: float, spy=FLAT) -> dict:
    """Daily frames: SPY, RSP and IWM ending at the given closes, `rising` sectors ending at 101 and the rest at 99."""
    frames = {"SPY": daily_frame(spy), "RSP": daily_frame(last(rsp)), "IWM": daily_frame(last(iwm))}
    for i, symbol in enumerate(BREADTH_SECTORS):
        frames[symbol] = daily_frame(last(101.0 if i < rising else 99.0))
    frames["^VIX"] = daily_frame(vix)
    frames["^VIX9D"], frames["^VIX3M"] = daily_frame([vix9d] * 5), daily_frame([vix3m] * 5)
    return frames


# --- Participation and small caps --------------------------------------------------------------------------------


def test_relative_return_over_20_sessions():
    spy = daily_frame([100.0] * 39 + [102.0])
    rsp = daily_frame([50.0] * 18 + [40.0] + [50.0] * 20 + [50.5])  # 20 sessions back is 50; the 40 one before
    assert relative_return(rsp, spy) == pytest.approx(0.01 - 0.02)
    assert relative_return(daily_frame(last(96.0)), daily_frame(FLAT)) == pytest.approx(-0.04)


def test_relative_return_uses_shared_dates_and_needs_21_closes():
    spy = daily_frame([100.0] * 30 + [110.0], start="2025-01-02")
    late = daily_frame([100.0] * 20 + [99.0], start="2025-01-16")  # starts 10 sessions later, ends the same day
    assert relative_return(late, spy) == pytest.approx(-0.01 - 0.10)
    assert relative_return(daily_frame([100.0] * 20), daily_frame([100.0] * 20)) is None
    assert relative_return(None, spy) is None and relative_return(late, None) is None


@pytest.mark.parametrize(
    "rel, label", [(0.02, "Broad"), (-0.01, "Broad"), (-0.0101, "Mixed"), (-0.03, "Mixed"), (-0.0301, "Narrow")]
)
def test_participation_bands(rel, label):
    assert participation(rel) == label


def test_participation_without_data():
    assert participation(None) is None


# --- Sectors ---------------------------------------------------------------------------------------------------


SECTOR_CLOSES = {  # (second-to-last, last) after 58 closes at 100; SPY flat, so the 20-day return is relative
    "XLK": (100, 104), "XLF": (110, 105), "XLE": (95, 97), "XLV": (100, 100), "XLI": (100, 101), "XLY": (100, 99),
    "XLP": (100, 98), "XLU": (100, 102), "XLB": (100, 97.5), "XLRE": (100, 96), "XLC": (100, 103),
}


def sector_frames() -> dict:
    frames = {s: daily_frame([100.0] * 58 + [float(a), float(b)]) for s, (a, b) in SECTOR_CLOSES.items()}
    return frames | {"SPY": daily_frame(FLAT)}


def test_day_change_and_above_the_50_day():
    assert day_change(daily_frame([100.0] * 58 + [110.0, 105.0])) == pytest.approx(105 / 110 - 1)
    assert day_change(daily_frame([100.0])) is None
    # 50-day average of 48 × 100, 100 and 101 is 100.02: 101 is above it; 100 is not above a flat 100
    assert above_ma(daily_frame([100.0] * 59 + [101.0])) is True
    assert above_ma(daily_frame(FLAT)) is False
    assert above_ma(daily_frame([100.0] * 49)) is None


def test_sectors_count_and_leaders_laggards():
    found = sectors(sector_frames())
    assert found["above"] == 5 and found["total"] == 11  # XLK, XLF, XLI, XLU, XLC
    assert found["leaders_today"] == ["XLK", "XLC"] and found["laggards_today"] == ["XLF", "XLRE"]
    assert found["leaders_20d"] == ["XLF", "XLK"] and found["laggards_20d"] == ["XLRE", "XLE"]
    rows = {r["symbol"]: r for r in found["rows"]}
    assert rows["XLF"]["change"] == pytest.approx(105 / 110 - 1) and rows["XLF"]["rel_20d"] == pytest.approx(0.05)
    assert rows["XLE"]["above_50"] is False and rows["XLE"]["name"] == "Energy"


def test_sectors_with_some_missing_count_only_those_with_data():
    frames = sector_frames()
    for symbol in ("XLK", "XLF", "XLE"):
        del frames[symbol]
    found = sectors(frames)
    assert found["above"] == 3 and found["total"] == 8
    assert found["leaders_today"] == ["XLC", "XLU"] and "XLK" not in found["leaders_20d"]


def test_sectors_without_any_data():
    found = sectors({"SPY": daily_frame(FLAT)})
    assert found["above"] is None and found["total"] == 0
    assert found["leaders_today"] == found["laggards_today"] == found["leaders_20d"] == []


# --- VIX ---------------------------------------------------------------------------------------------------------


def test_vix_trend_against_its_10_day_average():
    assert vix_trend(daily_frame([20.0] * 9 + [22.0])) == {"vix": 22.0, "avg": pytest.approx(20.2), "direction": "rising"}
    assert vix_trend(daily_frame([20.0] * 20 + [18.0]))["direction"] == "falling"
    assert vix_trend(daily_frame([20.0] * 10))["direction"] == "flat"
    assert vix_trend(daily_frame([20.0] * 9)) == {"vix": None, "avg": None, "direction": None}


def test_term_structure():
    stress = term_structure(daily_frame([21.0]), daily_frame([20.0]))
    assert stress == {"vix9d": 21.0, "vix3m": 20.0, "ratio": pytest.approx(1.05), "label": "Stress (inverted)"}
    assert term_structure(daily_frame([20.0]), daily_frame([20.0]))["label"] == "Normal"  # 1.0 is not above 1.0
    assert term_structure(None, daily_frame([20.0]))["label"] is None


# --- The point rule ----------------------------------------------------------------------------------------------


def test_signal_points():
    assert [relative_points(r) for r in (0.0, -0.01, -0.02, -0.03, -0.031, None)] == [1, 1, 0, 0, -1, None]
    assert [sector_points(n, 11) for n in (11, 7, 6, 5, 4, 0)] == [1, 1, 0, 0, -1, -1]
    assert sector_points(None, 0) is None
    assert sector_points(7, 10) == 1 and sector_points(4, 10) == 0 and sector_points(3, 10) == -1  # scaled to 11
    assert [vix_points(d) for d in ("falling", "rising", "flat", None)] == [1, -1, 0, None]
    assert [term_points(t) for t in ("Stress (inverted)", "Normal", None)] == [-1, 0, None]


@pytest.mark.parametrize(
    "points, expected",
    [
        ([1, 1, 0, 0, 0], ("Healthy", 2)),
        ([1, 0, 0, 0, 0], ("Mixed", 1)),
        ([1, -1, 0, -1, -1], ("Weak", -2)),
        ([-1, 0, 0, 0, 0], ("Mixed", -1)),
        ([1, 1, None, None, None], ("Unknown", 2)),  # fewer than 3 signals have data
        ([1, 1, 0, None, None], ("Healthy", 2)),
    ],
)
def test_breadth_label_rule(points, expected):
    assert breadth_label(points) == expected


# --- All together ------------------------------------------------------------------------------------------------


def test_weak_breadth_with_every_reason():
    b = market_breadth(scenario(96.0, 95.0, 3, [20.0] * 59 + [22.0], 23.0, 21.0))
    assert (b["label"], b["points"]) == ("Weak", -5)
    assert b["participation"]["rel"] == pytest.approx(-0.04) and b["small_caps"]["rel"] == pytest.approx(-0.05)
    assert b["signal_points"] == {"participation": -1, "small_caps": -1, "sectors": -1, "vix_trend": -1, "term": -1}
    assert b["line"] == "Breadth: Weak · Narrow · 3/11 sectors > 50-day · VIX rising · term inverted"
    assert b["reasons"] == [
        "Participation: equal-weight S&P (RSP) −4.0 pp vs S&P over 20 sessions, Narrow (−1)",
        "Small caps: Russell 2000 (IWM) −5.0 pp vs S&P over 20 sessions (−1)",
        "Sectors: 3 of 11 above their 50-day average (−1)",
        "VIX 22.0 vs its 10-day average 20.2: rising (−1)",
        "VIX term structure: 9-day / 3-month 1.10, Stress (inverted) (−1)",
        "Breadth points −5: Weak (Healthy at +2 or more, Weak at −2 or less)",
    ]


def test_healthy_breadth():
    b = market_breadth(scenario(101.0, 101.0, 11, [20.0] * 59 + [18.0], 15.0, 18.0))
    assert (b["label"], b["points"]) == ("Healthy", 4)
    assert b["line"] == "Breadth: Healthy · Broad · 11/11 sectors > 50-day · VIX falling · term normal"
    assert b["reasons"][-1] == "Breadth points +4: Healthy (Healthy at +2 or more, Weak at −2 or less)"
    assert b["reasons"][1] == "Small caps: Russell 2000 (IWM) +1.0 pp vs S&P over 20 sessions (+1)"


def test_missing_symbols_are_na():
    b = market_breadth({})
    assert b["label"] == "Unknown" and b["points"] == 0
    assert b["line"] == "Breadth: n/a · participation n/a · sectors n/a · VIX n/a · term n/a"
    assert b["reasons"] == [
        "Participation: n/a (no RSP or SPY prices)",
        "Small caps: n/a (no IWM or SPY prices)",
        "Sectors: n/a (no sector ETF prices)",
        "VIX trend: n/a (no VIX prices)",
        "VIX term structure: n/a (no VIX9D or VIX3M prices)",
        "Breadth: Unknown, fewer than 3 signals have data",
    ]
    assert json.loads(json.dumps(b, allow_nan=False)) == b


def test_breadth_is_strict_json():
    b = market_breadth(scenario(96.0, 95.0, 3, [20.0] * 59 + [22.0], 23.0, 21.0))
    json.dumps(b, allow_nan=False)
