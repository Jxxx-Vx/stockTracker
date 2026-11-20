"""tracker/mysize.py: "Your position" on a plan card, worked out from the user's own account size, max per stock and
risk per trade (data/settings.json), the plan's levels and the backtest's record for that plan type."""

import json
import math
from dataclasses import asdict

import pytest

from tracker import mysize
from tracker.config import SLIPPAGE
from tracker.plans import Plan, discount_plan, dip_plan, trend_plan

S = SLIPPAGE
PREFS = {"account_size": 100_000.0, "max_per_stock_pct": 10.0, "risk_per_trade_pct": 2.0, "scale_for_market": True}
STATS = {
    "from": "2021-11-22", "to": "2026-11-20", "symbols": 18,
    "plans": {
        "trend": {"trades": 729, "win_rate_pct": 34.43, "avg_win_pct": 13.48, "avg_loss_pct": -3.67,
                  "avg_return_pct": 2.24},
        "dip": {"trades": 53, "win_rate_pct": 60.38, "avg_win_pct": 6.56, "avg_loss_pct": -5.79,
                "avg_return_pct": 1.66},
        "discount": {"trades": 107, "win_rate_pct": 75.7, "avg_win_pct": 25.21, "avg_loss_pct": -19.96,
                     "avg_return_pct": 14.24},
    },
}


def plan(**kw) -> dict:
    base = dict(symbol="X", style="trend", kind="buy_zone", status="ok", order="limit", entry=100.0, stop=90.0)
    return asdict(Plan(**(base | kw)))


def level(mine, key):
    return next(row for row in mine["levels"] if row["key"] == key)


# --- single-entry plans -------------------------------------------------------------------------------------------


def test_a_trend_buy_limited_by_max_per_stock():
    mine = mysize.position(plan(), PREFS, stats=STATS)
    # risk per share 100.05 - 89.955 = 10.095 → 198 shares by risk; 10% of 100,000 at $100 → 100 shares
    assert mine["shares"] == 100 and mine["limited_by"] == "max per stock"
    assert mine["steps"] == [{"n": 1, "shares": 100, "price": 100.0, "cost": 10_000.0, "now": False}]
    assert mine["buy_line"] == "Buy 100 at $100.00 (~$10,000)"
    assert mine["cost"] == pytest.approx(10_000.0)
    assert mine["average"] == pytest.approx(100.0)
    assert mine["break_even"] == pytest.approx(100 * (1 + S) / (1 - S))
    assert mine["break_even"] > mine["average"]
    stop = level(mine, "stop")
    assert stop["pnl"] == pytest.approx(100 * 90 * (1 - S) - 100 * 100 * (1 + S))
    assert stop["pct_position"] == pytest.approx(stop["pnl"] / (10_000 * (1 + S)))
    assert stop["pct_account"] == pytest.approx(stop["pnl"] / 100_000)
    assert [row["key"] for row in mine["levels"]] == ["stop"], "a trend plan has no fixed target"
    assert mine["reward_risk"] is None
    assert "limited by max per stock" in mine["notes"]


def test_a_buy_limited_by_risk():
    mine = mysize.position(plan(stop=70.0), PREFS, stats=STATS)
    per_share = 100 * (1 + S) - 70 * (1 - S)
    assert mine["shares"] == math.floor(2000 / per_share) == 66
    assert mine["limited_by"] == "risk" and "limited by risk" in mine["notes"]
    assert -2000 <= level(mine, "stop")["pnl"] < -1950


def test_a_dip_plan_shows_the_target_and_reward_risk_and_the_dip_record():
    dip = asdict(dip_plan("X", day_high=100.0, low_10d=95.0, atr=2.0, ma20=110.0))
    assert dip["status"] == "ok"
    mine = mysize.position(dip, PREFS, stats=STATS)
    n, entry, stop, target = mine["shares"], dip["entry"], dip["stop"], dip["target"]
    assert mine["buy_line"] == f"Buy {n} above ${entry:,.2f} (~${n * entry:,.0f})"
    t = level(mine, "target")
    assert t["pnl"] == pytest.approx(n * (target * (1 - S) - entry * (1 + S)))
    assert mine["reward_risk"] == pytest.approx(t["pnl"] / -level(mine, "stop")["pnl"])
    ex = mine["expected"]
    assert ex["type"] == "dip" and ex["trades"] == 53
    assert ex["dollars"] == pytest.approx(mine["cost"] * (1 + S) * 0.0166)
    assert ex["line"].startswith("Past results for this plan type: wins 60% of the time, avg win +6.6%, avg loss −5.8%")
    assert "expected about +$" in ex["line"] and ex["line"].endswith("on this position")
    assert "survivorship" in ex["note"] and "not a prediction" in ex["note"]


def test_a_day_plan_has_no_history_yet():
    day = plan(style="day", kind="up", order="trigger", entry=50.0, stop=49.0, target=53.0, reward_risk=3.0)
    mine = mysize.position(day, PREFS, stats=STATS)
    assert mine["expected"] == {"type": None, "line": "Past results for this plan type: no history yet"}
    assert "exp" not in mine["compact"]


def test_market_scaling_shrinks_the_size_and_says_why():
    meta = {"mood": {"mood": "Risk-off"}, "volatility": {"X": {"label": "Extreme", "atr_pct": 0.07, "factor": 0.4}}}
    scale = mysize.market_scale(meta, "X")
    assert scale == (pytest.approx(0.16), ["0.4× for Risk-off", "0.4× for Extreme volatility"])
    mine = mysize.position(plan(), PREFS, scale=scale, stats=STATS)
    assert mine["shares"] == 16 and mine["factor"] == pytest.approx(0.16)
    assert mine["notes"][0] == "scaled 0.4× for Risk-off · 0.4× for Extreme volatility"
    off = mysize.position(plan(), PREFS | {"scale_for_market": False}, scale=scale, stats=STATS)
    assert off["shares"] == 100 and not any(note.startswith("scaled") for note in off["notes"])


def test_a_calm_market_scales_nothing():
    meta = {"mood": {"mood": "Risk-on"}, "volatility": {"X": {"label": "Normal", "factor": 1.0}}}
    assert mysize.market_scale(meta, "X") == (1.0, [])
    assert mysize.market_scale({}, "X") == (1.0, []), "an unknown mood and volatility leave the size alone"
    mixed = {"mood": {"mood": "Mixed"}, "volatility": {"X": {"label": "High"}}}
    assert mysize.market_scale(mixed, "X") == (pytest.approx(0.42), ["0.6× for Mixed", "0.7× for High volatility"])


# --- discount ladders ---------------------------------------------------------------------------------------------


def _ladder():
    d = asdict(discount_plan("X", price=65.0, high_52w=100.0, atr=3.0, quality=(True, "quality 90")))
    assert d["status"] == "ok" and [t["now"] for t in d["ladder"]] == [True, True, False]
    return d


def test_a_discount_ladder_splits_into_three_tranches_buying_now_at_todays_price():
    d = _ladder()
    mine = mysize.position(d, PREFS, stats=STATS)
    n = mine["shares"]
    assert [s["n"] for s in mine["steps"]] == [1, 2, 3]
    assert [s["price"] for s in mine["steps"]] == [65.0, 65.0, pytest.approx(60.0)]
    assert [s["now"] for s in mine["steps"]] == [True, True, False]
    shares = [s["shares"] for s in mine["steps"]]
    assert sum(shares) == n and max(shares) - min(shares) <= 1 and shares == sorted(shares), "the extra go last"
    assert mine["cost"] == pytest.approx(sum(s["shares"] * s["price"] for s in mine["steps"]))
    assert mine["cost"] <= 10_000 + 1e-6 and -level(mine, "stop")["pnl"] <= 2000 + 1e-6
    a, b, c = mine["steps"]
    assert mine["buy_line"] == (f"Buy {a['shares']} now (~${a['cost']:,.0f}) · {b['shares']} now (~${b['cost']:,.0f})"
                                f" · {c['shares']} at $60.00 (~${c['cost']:,.0f})")
    assert mine["compact"].startswith(f"Yours: {a['shares'] + b['shares']} now + {c['shares']} at $60.00 · worst −$")
    assert "exp +$" in mine["compact"]


def test_a_discount_ladder_shows_sell_half_with_the_rest_and_the_old_high():
    d = _ladder()
    mine = mysize.position(d, PREFS, stats=STATS)
    n, avg, target = mine["shares"], mine["average"], d["target"]
    sold, rest = n // 2, n - n // 2
    half = level(mine, "sell_half")
    banked = sold * (target * (1 - S) - avg * (1 + S))
    assert half["pnl"] == pytest.approx(banked + rest * (target - avg * (1 + S)))
    assert half["sold"] == sold and half["rest"] == rest
    assert half["rest_value"] == pytest.approx(rest * target)
    assert f"sell {sold}" in half["label"].lower()
    high = level(mine, "old_high")
    assert high["price"] == 100.0
    assert high["pnl"] == pytest.approx(banked + rest * (100.0 * (1 - S) - avg * (1 + S)))
    assert [row["key"] for row in mine["levels"]] == ["stop", "sell_half", "old_high"]
    assert mine["reward_risk"] == pytest.approx(half["pnl"] / -level(mine, "stop")["pnl"])
    assert mine["expected"]["type"] == "discount"


def test_shares_never_break_the_limits_after_the_split():
    d = _ladder()
    for account in (3_000, 10_000, 47_123, 140_000, 1_000_000):
        mine = mysize.position(d, PREFS | {"account_size": float(account)}, stats=STATS)
        assert mine["cost"] <= account * 0.10 + 1e-6
        if mine["shares"]:
            assert -level(mine, "stop")["pnl"] <= account * 0.02 + 1e-6
        assert all(isinstance(s["shares"], int) for s in mine["steps"])


# --- when there is nothing to size ------------------------------------------------------------------------------


def test_without_an_account_size_a_hint():
    assert mysize.position(plan(), PREFS | {"account_size": None}) == {"hint": mysize.HINT}
    assert mysize.HINT == "Set your account size in Auto to see shares"


@pytest.mark.parametrize("bad", [
    plan(status="no_buy", entry=None, stop=None), plan(status="no_plan", entry=None, stop=None),
    plan(status="skip"), plan(stop=100.0), plan(stop=None), plan(entry=float("nan")),
])
def test_plans_without_usable_levels_get_nothing(bad):
    assert mysize.position(bad, PREFS) is None
    assert mysize.position(bad, PREFS | {"account_size": None}) is None


def test_a_wait_plan_with_levels_is_sized():
    on_deck = asdict(trend_plan("X", "Near the 200-day", price=95.0, ma50=90.0, ma200=96.0, atr=2.0, low_20d=80.0))
    assert on_deck["status"] == "wait"
    mine = mysize.position(on_deck, PREFS, stats=STATS)
    assert mine["shares"] > 0 and mine["buy_line"].startswith(f"Buy {mine['shares']} on a close above $")


def test_an_account_too_small_for_one_share():
    mine = mysize.position(plan(entry=500.0, stop=450.0), PREFS | {"account_size": 1000.0}, stats=STATS)
    assert mine["shares"] == 0 and mine["cost"] == 0
    assert "less than one share" in mine["message"]
    assert mine["compact"] == "Yours: 0 shares"


# --- the detail payload and the stats file -----------------------------------------------------------------------


def test_with_positions_adds_mine_to_copies_of_each_plan():
    plans = {"trend_plan": plan(), "dip_plan": None, "day_plan": plan(status="no_plan", entry=None, stop=None)}
    meta = {"mood": {"mood": "Mixed"}}
    out = mysize.with_positions(plans, meta, "X", PREFS, STATS)
    assert out["trend_plan"]["mine"]["shares"] == 60 and out["dip_plan"] is None
    assert "mine" not in out["day_plan"] and "mine" not in plans["trend_plan"], "the originals stay as they were"


def test_load_stats_reads_the_committed_file_and_tolerates_a_bad_one(tmp_path):
    stats = mysize.load_stats()
    assert set(stats["plans"]) == {"trend", "dip", "discount"}
    for row in stats["plans"].values():
        assert row["trades"] > 0 and 0 <= row["win_rate_pct"] <= 100
    bad = tmp_path / "plan_stats.json"
    bad.write_text("{", encoding="utf-8")
    assert mysize.load_stats(bad) == {}
    assert mysize.load_stats(tmp_path / "missing.json") == {}
    bad.write_text(json.dumps({"plans": {"trend": {"trades": "x"}}}), encoding="utf-8")
    mine = mysize.position(plan(), PREFS, stats=mysize.load_stats(bad))
    assert mine["expected"]["line"].endswith("no history yet")


def test_math_line_shows_the_budget_the_scaling_and_the_unscaled_size():
    from tracker import mysize
    prefs = {"account_size": 150000, "max_per_stock_pct": 100, "risk_per_trade_pct": 4, "scale_for_market": True}
    line = mysize._math_line(prefs, 150000, 0.16, ["0.4× for Risk-off", "0.4× for Extreme volatility"],
                             301.60, 226.20, 12, "risk", 24000)
    assert line.startswith("Risk 4% of $150,000 = $6,000 × 0.16 for the market")
    assert "= $960 ÷ $75.66 lost per share at the stop" in line and "= 12 shares." in line
    assert "Without the market scaling: 79 shares" in line
    plain = mysize._math_line(prefs | {"scale_for_market": False}, 150000, 1.0, [], 301.60, 226.20, 79, "risk", 150000)
    assert "for the market" not in plain and "Without the market scaling" not in plain and "= 79 shares." in plain
