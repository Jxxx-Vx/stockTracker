"""scripts/backtest_plans.py: the plans run on synthetic bars, with no look-ahead (a trade that closed by day k is
the same whether or not the bars after k exist)."""

import importlib.util
import math
import sys

import numpy as np
import pandas as pd
import pytest

from tracker.config import ROOT

spec = importlib.util.spec_from_file_location("backtest_plans", ROOT / "scripts" / "backtest_plans.py")
bp = importlib.util.module_from_spec(spec)
sys.modules.setdefault("backtest_plans", bp)
spec.loader.exec_module(bp)


def frame(closes):
    close = pd.Series(closes, index=pd.bdate_range("2020-01-01", periods=len(closes)), dtype=float)
    return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                         "volume": 1_000_000.0})


def wave(n=900, seed=7):
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    return list(100 * np.exp(0.35 * np.sin(t / 60) + np.cumsum(rng.normal(0, 0.025, n))))


@pytest.mark.parametrize("runner, params", [
    (bp.run_trend, bp.TREND), (bp.run_dip, bp.DIP_OLD), (bp.run_dip, bp.REBOUND), (bp.run_discount, bp.DISCOUNT),
])
def test_no_look_ahead(runner, params):
    closes = wave()
    full = runner(bp.indicators("X", frame(closes)), params)
    assert full, "the synthetic series should trade"
    cut = 700
    part = runner(bp.indicators("X", frame(closes[:cut])), params)
    done = [(t.entry_day, t.exit_day, round(t.ret, 10)) for t in full if t.exit_day < cut - 1 and t.reason != "open at end"]
    seen = [(t.entry_day, t.exit_day, round(t.ret, 10)) for t in part if t.reason != "open at end"]
    assert done == seen[:len(done)]


def test_a_discount_ladder_buys_its_tranches_and_sells_half_at_halfway():
    # up to 100, down to 65 (two tranches), back to 100
    closes = [60 + i * 40 / 260 for i in range(260)] + [100 - i for i in range(36)] + [65 + i for i in range(36)]
    [trade] = bp.run_discount(bp.indicators("X", frame(closes)), bp.DISCOUNT | {"hold": 252})
    assert trade.reason in ("trail", "open at end") and trade.ret > 0.10
    assert math.isfinite(trade.ret)


def test_plan_stats_sums_each_plan_type_from_its_trades():
    trades = [bp.Trade("A", 0, 5, 0.10, "target"), bp.Trade("A", 6, 9, -0.04, "stop"),
              bp.Trade("B", 1, 4, 0.02, "time"), bp.Trade("B", 5, 7, -0.08, "stop")]
    stats = bp.summary(trades)
    assert stats == {"trades": 4, "win_rate_pct": 50.0, "avg_win_pct": 6.0, "avg_loss_pct": -6.0,
                     "avg_return_pct": 0.0}
    assert bp.summary([]) == {"trades": 0, "win_rate_pct": None, "avg_win_pct": None, "avg_loss_pct": None,
                              "avg_return_pct": None}
    assert bp.summary([bp.Trade("A", 0, 5, 0.03, "target")])["avg_loss_pct"] is None


def test_write_stats_saves_trend_dip_and_discount_for_the_page(tmp_path):
    closes = wave()
    daily = frame(closes).reset_index(names="date")
    daily["symbol"], daily["adj_close"] = "X", daily["close"]
    parquet = tmp_path / "daily.parquet"
    daily.to_parquet(parquet)
    watch = tmp_path / "watchlist.toml"
    watch.write_text('[[ticker]]\nsymbol = "X"\nname = "X"\nkind = "stock"\n', encoding="utf-8")
    out = tmp_path / "plan_stats.json"
    assert bp.main(["--daily", str(parquet), "--watchlist", str(watch), "--quick", "--write-stats", str(out)]) == 0
    import json
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert set(saved["plans"]) == {"trend", "dip", "discount", "short"}
    assert saved["symbols"] == 1 and saved["from"] < saved["to"]
    for stats in saved["plans"].values():
        assert set(stats) == {"trades", "win_rate_pct", "avg_win_pct", "avg_loss_pct", "avg_return_pct"}
    assert saved["plans"]["trend"]["trades"] > 0


def test_last_years_keeps_only_the_recent_bars():
    frames = {"X": frame([100.0] * 800), "Y": frame([50.0] * 300)}
    cut = bp.last_years(frames, 2)
    end = frames["X"].index.max()
    for symbol, g in cut.items():
        assert g.index.min() > end - pd.Timedelta(days=731) and g.index.max() == frames[symbol].index.max()
    assert len(cut["X"]) == 522 and len(cut["Y"]) == 22, "counted back from the latest date in any frame"
