"""Backtest the trade plans on real daily prices: trend, dip (rebound), discount and the trend short, over a small
parameter grid.

    python scripts/backtest_plans.py                              # data/daily.parquet of the home folder
    python scripts/backtest_plans.py --daily path/to/daily.parquet
    python scripts/backtest_plans.py --fetch-years 10 --cache scratch/daily10y.parquet   # a longer check
    python scripts/backtest_plans.py --quick --last-years 2 --write-stats tracker/plan_stats.json   # the page's stats

Each plan runs on every non-leveraged watchlist name with enough history, one position (or one discount ladder)
per name at a time. There is no look-ahead: a plan is worked out from the bars up to a day's close, and its orders
can only fill from the next day's bar on (a limit fills when the day's low reaches it, at the lower of the open and
the limit; a trigger when the high reaches it, at the higher of the open and the trigger; a stop when the low
reaches it, at the lower of the open and the stop). When one bar touches both the stop and a target, the stop
wins, as in the accounts. Every fill pays 0.05% slippage. Trades still open at the end are closed at the last
close and counted.

What it can't test: the news gates (no headline history), the fundamentals quality gate (Yahoo gives today's
numbers only), the market regime sizing and the heat cap (sizing, not entries), and intraday fills.

Per plan it reports trades, win rate, average and median return, average holding time in trading days and the
worst trade. A discount "trade" is one whole ladder: its P&L over the money it put in.

--write-stats saves, per plan type (trend, dip, discount) with the chosen settings, the trades, win rate, average
win, average loss and average return (as percentages) to a JSON file. tracker/plan_stats.json, written from the last 2
years of the live data folder (--last-years 2), feeds the plan cards' "Past results for this plan type" (tracker.mysize). Those numbers come
from today's watchlist, so they carry survivorship bias: a historical estimate, not a prediction.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SLIPPAGE = 0.0005
HIGH_DAYS = 252  # the 52-week high


# --- Data -------------------------------------------------------------------------------------------------------


def watchlist_symbols(path: Path) -> list[str]:
    """The watchlist's stocks and ETFs; leveraged funds are day trades only and never planned."""
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return [t["symbol"] for t in raw.get("ticker", []) if t.get("kind") in ("stock", "etf")]


def load_daily(path: Path) -> dict[str, pd.DataFrame]:
    """The long daily frame (symbol, date, open, high, low, close, adj_close, volume) as one frame per symbol."""
    frame = pd.read_parquet(path)
    if "symbol" not in frame.columns:
        frame = frame.reset_index()
    frame["date"] = pd.to_datetime(frame["date"])
    out = {}
    for symbol, g in frame.groupby("symbol"):
        g = g.sort_values("date").set_index("date")[["open", "high", "low", "close", "volume"]].dropna()
        out[symbol] = g[(g[["open", "high", "low", "close"]] > 0).all(axis=1)]
    return out


def last_years(frames: dict[str, pd.DataFrame], years: float) -> dict[str, pd.DataFrame]:
    """Each frame cut to the bars of the last `years` years, counted back from the latest date in any of them."""
    end = max(g.index.max() for g in frames.values())
    start = end - pd.Timedelta(days=round(365.25 * years))
    return {symbol: g[g.index > start] for symbol, g in frames.items()}


def fetch_daily(symbols: list[str], years: int, cache: Path) -> Path:
    """Download `years` of daily bars from Yahoo into `cache` (long format) and return its path."""
    import yfinance as yf

    raw = yf.download(symbols, period=f"{years}y", interval="1d", auto_adjust=False, group_by="ticker",
                      progress=False, threads=True)
    rows = []
    for symbol in symbols:
        if symbol not in raw.columns.get_level_values(0):
            continue
        g = raw[symbol].rename(columns=lambda c: str(c).lower().replace(" ", "_")).dropna(how="all")
        g = g.reset_index().rename(columns={"Date": "date"})
        g["symbol"] = symbol
        rows.append(g[["symbol", "date", "open", "high", "low", "close", "adj_close", "volume"]])
    cache.parent.mkdir(parents=True, exist_ok=True)
    pd.concat(rows).to_parquet(cache)
    return cache


@dataclass
class Bars:
    """One symbol's bars with every indicator a plan reads, each known at that day's close."""

    symbol: str
    dates: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray
    atr: np.ndarray
    ma20: np.ndarray
    ma50: np.ndarray
    ma200: np.ndarray
    ma50_prev: np.ndarray
    ma200_prev: np.ndarray
    high252: np.ndarray
    low10: np.ndarray
    low20: np.ndarray
    vol20: np.ndarray
    rsi: np.ndarray


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / down.replace(0, np.nan))


def indicators(symbol: str, g: pd.DataFrame) -> Bars:
    close = g["close"]
    tr = pd.concat([g["high"] - g["low"], (g["high"] - close.shift()).abs(), (g["low"] - close.shift()).abs()],
                   axis=1).max(axis=1)
    ma50 = close.rolling(50).mean()
    ma200 = close.rolling(200).mean()
    return Bars(
        symbol,
        g.index.values,
        g["open"].to_numpy(float), g["high"].to_numpy(float), g["low"].to_numpy(float), close.to_numpy(float),
        g["volume"].to_numpy(float),
        tr.rolling(14).mean().to_numpy(float),
        close.rolling(20).mean().to_numpy(float),
        ma50.to_numpy(float), ma200.to_numpy(float),
        ma50.shift(10).to_numpy(float), ma200.shift(20).to_numpy(float),
        g["high"].rolling(HIGH_DAYS, min_periods=HIGH_DAYS).max().to_numpy(float),
        g["low"].rolling(10).min().to_numpy(float),
        g["low"].rolling(20).min().to_numpy(float),
        g["volume"].rolling(20).mean().shift(1).to_numpy(float),
        _rsi(close).to_numpy(float),
    )


# --- Trades -----------------------------------------------------------------------------------------------------


@dataclass
class Trade:
    symbol: str
    entry_day: int
    exit_day: int
    ret: float  # P&L over the money put in
    reason: str


@dataclass
class Result:
    name: str
    params: dict
    trades: list[Trade] = field(default_factory=list)

    def stats(self) -> dict:
        rets = [t.ret for t in self.trades]
        if not rets:
            return {"trades": 0, "win": math.nan, "avg": math.nan, "median": math.nan, "hold": math.nan,
                    "worst": math.nan, "symbols": 0}
        return {
            "trades": len(rets),
            "win": sum(r > 0 for r in rets) / len(rets),
            "avg": float(np.mean(rets)),
            "median": float(median(rets)),
            "hold": float(np.mean([t.exit_day - t.entry_day for t in self.trades])),
            "worst": min(rets),
            "symbols": len({t.symbol for t in self.trades}),
        }


def _buy(price: float) -> float:
    return price * (1 + SLIPPAGE)


def _sell(price: float) -> float:
    return price * (1 - SLIPPAGE)


def _ok(*values: float) -> bool:
    return all(np.isfinite(v) for v in values)


# --- Trend (the current plan, unchanged) ------------------------------------------------------------------------


def setup_label(price, ma50, ma200, ma50_prev) -> str:
    if price > ma50 and price > ma200:
        return "Uptrend"
    if ma50 >= price > ma200:
        return "Pullback"
    if 0.95 * ma200 <= price <= ma200:
        return "Near200"
    if ma50 < price < ma200 and ma50 > ma50_prev:
        return "TurningUp"
    if price < ma50 and price < ma200 and ma50 < ma200:
        return "Downtrend"
    return "BreakingDown"


def run_trend(b: Bars, p: dict) -> list[Trade]:
    """Uptrend/pullback: buy now within 3% of the 50-day (next open, up to the cap), else a limit at the 50-day for
    the next day. On deck: a close above 1.01× the 200-day buys the next open, when the stop is within 10%. Stops
    trail after each close above the 50-day (the lower of the 50-day − ½ ATR and the close − 1 ATR)."""
    trades, n = [], len(b.c)
    pos = None
    pending = None  # (kind, level, stop) for tomorrow
    for t in range(201, n):
        if pos is None and pending is not None:
            kind, level, stop = pending
            fill = None
            if kind == "market" and b.o[t] <= level:
                fill = b.o[t]
            elif kind == "limit" and b.l[t] <= level:
                fill = min(b.o[t], level)
            if fill is not None and stop < fill:
                pos = {"entry": _buy(fill), "day": t, "stop": stop}
        pending = None
        if pos is not None and t > pos["day"] and b.l[t] <= pos["stop"]:
            trades.append(Trade(b.symbol, pos["day"], t, _sell(min(b.o[t], pos["stop"])) / pos["entry"] - 1, "stop"))
            pos = None
        if not _ok(b.ma50[t], b.ma200[t], b.atr[t], b.ma50_prev[t], b.low20[t]):
            continue
        if pos is not None:
            if b.c[t] > b.ma50[t]:
                new = min(b.ma50[t] - p["stop_ma50_atr"] * b.atr[t], b.c[t] - b.atr[t])
                pos["stop"] = max(pos["stop"], new)
            continue
        setup = setup_label(b.c[t], b.ma50[t], b.ma200[t], b.ma50_prev[t])
        if setup in ("Uptrend", "Pullback"):
            cap = 1.03 * b.ma50[t]
            entry = b.c[t] if b.c[t] <= cap else b.ma50[t]
            stop = min(b.ma50[t] - p["stop_ma50_atr"] * b.atr[t], entry - b.atr[t])
            pending = ("market", cap, stop) if b.c[t] <= cap else ("limit", b.ma50[t], stop)
        if p.get("on_deck", True) and _ok(b.ma50[t - 1], b.ma200[t - 1], b.ma50_prev[t - 1]):
            # yesterday's on-deck plan: a close above 1.01× yesterday's 200-day buys tomorrow's open
            before = setup_label(b.c[t - 1], b.ma50[t - 1], b.ma200[t - 1], b.ma50_prev[t - 1])
            trigger = 1.01 * b.ma200[t - 1]
            if before in ("Near200", "TurningUp") and b.c[t] > trigger:
                stop = trigger - max(b.atr[t], trigger - b.low20[t])
                if (trigger - stop) / trigger <= 0.10:
                    pending = ("market", math.inf, stop)
    if pos is not None:
        trades.append(Trade(b.symbol, pos["day"], n - 1, _sell(b.c[-1]) / pos["entry"] - 1, "open at end"))
    return trades


# --- Trend short ----------------------------------------------------------------------------------------------

BORROW_FEE = 0.005  # a year, on the entry value (tracker/config.py BORROW_FEE_RATE)
# The market filter's days: the dates QQQ closed under its own 50-day average, a stand-in for the Mixed and Risk-off
# moods the Rules account shorts on (the mood itself needs breadth history the price file doesn't hold).
WEAK_DAYS: set = set()


def set_weak_days(frames: dict[str, pd.DataFrame], benchmark: str = "QQQ") -> None:
    WEAK_DAYS.clear()
    g = frames.get(benchmark)
    if g is None:
        return
    below = g["close"] < g["close"].rolling(50).mean()
    WEAK_DAYS.update(g.index[below.to_numpy()].to_numpy())


def _cover(price: float) -> float:
    return price * (1 + SLIPPAGE)


def run_short(b: Bars, p: dict) -> list[Trade]:
    """The trend short, the mirror of the trend buy, for Downtrend and Breaking-down names (a name below its 50-day
    average). Each close plans tomorrow's one order: within `rally_atr` ATRs under the 50-day, a sell-short limit at
    the 50-day (a rally up to it, filled at the higher of the open and the limit); otherwise a sell-short trigger
    `break_factor` × the 20-day low (a break below it, filled at the lower of the open and the trigger). The stop sits
    `stop_atr` ATRs above the 50-day for the rally, one ATR above the entry for the break; a plan risking more than
    `max_risk` waits. Target: "support" (the 20-day low when it is below the entry, else `target_r` R) or "R"
    (`target_r` × the risk). With `trail`, after each close under the 50-day the stop comes down to the higher of
    the 50-day + `stop_atr` ATR and the close + 1 ATR. The stop is checked first; the borrow fee is charged per
    calendar day held. The return is the P&L over the short's entry value."""
    trades, n = [], len(b.c)
    pos, pending = None, None
    for t in range(201, n):
        if pos is None and pending is not None:
            kind, level, stop, target = pending
            fill = None
            if kind == "limit" and b.h[t] >= level:
                fill = max(b.o[t], level)
            elif kind == "trigger" and b.l[t] <= level:
                fill = min(b.o[t], level)
            if fill is not None and stop > fill and (target is None or target < fill):
                pos = {"entry": _sell(fill), "day": t, "stop": stop, "target": target}
        pending = None
        if pos is not None and t > pos["day"]:
            out = None
            if b.h[t] >= pos["stop"]:
                out = (_cover(max(b.o[t], pos["stop"])), "stop")
            elif pos["target"] is not None and b.l[t] <= pos["target"]:
                out = (_cover(min(b.o[t], pos["target"])), "target")
            if out is not None:
                days = (b.dates[t] - b.dates[pos["day"]]) / np.timedelta64(1, "D")
                ret = (pos["entry"] - out[0]) / pos["entry"] - BORROW_FEE * days / 365
                trades.append(Trade(b.symbol, pos["day"], t, ret, out[1]))
                pos = None
        if not _ok(b.ma50[t], b.ma200[t], b.atr[t], b.ma50_prev[t], b.low20[t]):
            continue
        if pos is not None:
            if p["trail"] and b.c[t] < b.ma50[t]:
                new = max(b.ma50[t] + p["stop_atr"] * b.atr[t], b.c[t] + b.atr[t])
                pos["stop"] = min(pos["stop"], new)
            continue
        setup = setup_label(b.c[t], b.ma50[t], b.ma200[t], b.ma50_prev[t])
        if setup not in ("Downtrend", "BreakingDown") or not b.c[t] < b.ma50[t]:
            continue
        if p["market"] == "weak" and b.dates[t] not in WEAK_DAYS:
            continue
        rally = b.ma50[t] - b.c[t] <= p["rally_atr"] * b.atr[t]
        if rally and p["mode"] != "break":
            kind, entry = "limit", b.ma50[t]
            stop = b.ma50[t] + p["stop_atr"] * b.atr[t]
        elif p["mode"] != "rally":
            kind, entry = "trigger", p["break_factor"] * b.low20[t]
            stop = entry + b.atr[t]
        else:
            continue
        if (stop - entry) / entry > p["max_risk"]:
            continue
        risk = stop - entry
        target = entry - p["target_r"] * risk
        if p["target"] == "support" and kind == "limit" and b.low20[t] < entry:
            target = b.low20[t]
        pending = (kind, entry, stop, target)
    if pos is not None:
        days = (b.dates[-1] - b.dates[pos["day"]]) / np.timedelta64(1, "D")
        ret = (pos["entry"] - _cover(b.c[-1])) / pos["entry"] - BORROW_FEE * days / 365
        trades.append(Trade(b.symbol, pos["day"], n - 1, ret, "open at end"))
    return trades


# --- Dip / rebound ----------------------------------------------------------------------------------------------


def run_dip(b: Bars, p: dict) -> list[Trade]:
    """The dip plan. `trigger`: "oversold" (the old A21 test: RSI ≤ 35 and 1.5 ATR under the 50-day, with the
    200-day intact) or "drop" (a 5-day fall of `drop_atr` ATRs or `drop_pct`, or the oversold test, armed for
    `armed_days`). Stabilisation: an up-close, then a trigger above that day's high the next day. Stop: the 10-day
    low − ½ ATR. Target: "ma20" (old) or a `retrace` share of the drop back up. A plan under `min_rr` reward:risk is
    skipped. Time stop: `hold` trading days."""
    trades, n = [], len(b.c)
    pos, armed_until = None, -1
    pending = None
    for t in range(201, n):
        if pos is None and pending is not None:
            level, stop, target = pending
            if b.h[t] >= level:
                fill = max(b.o[t], level)
                if stop < fill < target:
                    pos = {"entry": _buy(fill), "day": t, "stop": stop, "target": target}
        pending = None
        if pos is not None and t > pos["day"]:
            if b.l[t] <= pos["stop"]:
                trades.append(Trade(b.symbol, pos["day"], t, _sell(min(b.o[t], pos["stop"])) / pos["entry"] - 1,
                                    "stop"))
                pos = None
            elif b.h[t] >= pos["target"]:
                trades.append(Trade(b.symbol, pos["day"], t, _sell(max(b.o[t], pos["target"])) / pos["entry"] - 1,
                                    "target"))
                pos = None
            elif t - pos["day"] >= p["hold"]:
                trades.append(Trade(b.symbol, pos["day"], t, _sell(b.c[t]) / pos["entry"] - 1, "time"))
                pos = None
        if pos is not None or not _ok(b.ma50[t], b.ma200[t], b.atr[t], b.rsi[t], b.low10[t], b.ma20[t]):
            continue
        intact = (_ok(b.ma200_prev[t]) and b.ma200[t] > b.ma200_prev[t]) or b.c[t] >= 0.85 * b.ma200[t]
        oversold = b.rsi[t] <= 35 and b.c[t] <= b.ma50[t] - 1.5 * b.atr[t]
        if p["trigger"] == "oversold":
            fired = oversold and intact
        else:
            move = b.c[t] - b.c[t - 5]
            fired = move <= -p["drop_atr"] * b.atr[t] or b.c[t] / b.c[t - 5] - 1 <= -p["drop_pct"] or oversold
            if p.get("need_intact"):
                fired = fired and intact
            if p.get("floor_ma200") is not None:
                fired = fired and b.c[t] >= p["floor_ma200"] * b.ma200[t]
        if fired:
            armed_until = t + p.get("armed_days", 0)
        if t > armed_until:
            continue
        if not b.c[t] > b.c[t - 1]:  # the first sign of a bounce
            continue
        level = b.h[t] * 1.001
        stop = b.low10[t] - 0.5 * b.atr[t]
        if p["target"] == "ma20":
            target = b.ma20[t]
        else:
            lows = b.l[t - 9: t + 1]
            k = t - 9 + int(np.argmin(lows))
            high_before = b.h[max(0, k - 10): k + 1].max()
            target = b.l[k] + p["retrace"] * (high_before - b.l[k])
        if not stop < level < target or (target - level) / (level - stop) < p["min_rr"]:
            continue
        pending = (level, stop, target)
    if pos is not None:
        trades.append(Trade(b.symbol, pos["day"], n - 1, _sell(b.c[-1]) / pos["entry"] - 1, "open at end"))
    return trades


# --- Discount ladders ------------------------------------------------------------------------------------------


def run_discount(b: Bars, p: dict) -> list[Trade]:
    """A ladder of three equal-money tranches at `levels` below the 52-week high. It starts on a close at least
    levels[0] below the high (and no deeper than `max_depth`); a tranche whose level is at or above the close buys
    the next open, the rest wait as limits at their levels. Stop: `stop` under the planned average (the levels, with
    the close standing in for the ones already passed). Exit: `sell_part` of every tranche at `half` of the way
    from the planned average back to the high (the unfilled tranches are then cancelled and, with `breakeven`, the
    stop rises to the average cost); the rest trails `trail_atr` ATRs under the highest close since. A `hold`-day
    time limit from the first fill. `knife`: no tranche buys the day after a close at a 20-day low on 1.5x the
    average volume or more. A finished ladder leaves the name alone for `cooldown` days."""
    trades, n = [], len(b.c)
    lad = None
    rest_until = -1
    for t in range(HIGH_DAYS, n):
        if lad is not None:
            # 1. fills of the orders set at yesterday's close
            for tr in lad["tranches"]:
                if tr["filled"] or tr["order"] is None:
                    continue
                if tr["order"] == "now":
                    fill = b.o[t]
                elif b.l[t] <= tr["level"]:
                    fill = min(b.o[t], tr["level"])
                else:
                    continue
                tr.update(filled=True, day=t, shares=1.0 / _buy(fill), shares0=1.0 / _buy(fill))
                lad["first"] = t if lad["first"] is None else lad["first"]
            held = [tr for tr in lad["tranches"] if tr["filled"] and tr["shares"] > 0 and t > tr["day"]]
            # 2. exits: the shared stop first, then the part-sale target
            if held and b.l[t] <= lad["stop"]:
                px = _sell(min(b.o[t], lad["stop"]))
                for tr in held:
                    lad["proceeds"] += tr["shares"] * px
                    tr["shares"] = 0.0
            elif held and not lad["halved"] and b.h[t] >= lad["target"]:
                px = _sell(max(b.o[t], lad["target"]))
                for tr in held:
                    sold = tr["shares"] * p["sell_part"]
                    lad["proceeds"] += sold * px
                    tr["shares"] -= sold
                lad["halved"], lad["peak"] = True, b.c[t]
                for tr in lad["tranches"]:
                    if not tr["filled"]:
                        tr["cancelled"] = True
                if p["breakeven"]:
                    filled = [tr for tr in lad["tranches"] if tr["filled"]]
                    avg = len(filled) / sum(tr["shares0"] for tr in filled)
                    lad["stop"] = max(lad["stop"], avg)
            # 3. after the close: trail, time limit
            left = [tr for tr in lad["tranches"] if tr["filled"] and tr["shares"] > 0]
            if lad["halved"] and left and _ok(b.atr[t]):
                lad["peak"] = max(lad["peak"], b.c[t])
                lad["stop"] = max(lad["stop"], lad["peak"] - p["trail_atr"] * b.atr[t])
            if left and lad["first"] is not None and t - lad["first"] >= p["hold"]:
                for tr in left:
                    lad["proceeds"] += tr["shares"] * _sell(b.c[t])
                    tr["shares"] = 0.0
                left = []
            # 4. done?
            filled = [tr for tr in lad["tranches"] if tr["filled"]]
            if filled and not left:
                trades.append(Trade(b.symbol, lad["first"], t, lad["proceeds"] / len(filled) - 1,
                                    "trail" if lad["halved"] else "stop or time"))
                lad, rest_until = None, t + p["cooldown"]
                continue
            if not filled and (b.c[t] <= lad["stop"] or t - lad["start"] >= p["hold"]):
                lad, rest_until = None, t + p["cooldown"]
                continue
            # 5. tomorrow's orders
            _set_orders(lad, b, t, p)
            continue
        if t <= rest_until:
            continue
        H = b.high252[t]
        if not _ok(H, b.atr[t]) or b.c[t] > (1 - p["levels"][0]) * H:
            continue
        if 1 - b.c[t] / H > p["max_depth"]:
            continue
        if p.get("floor_ma200") is not None and _ok(b.ma200[t]) and b.c[t] < p["floor_ma200"] * b.ma200[t]:
            continue
        levels = [(1 - d) * H for d in p["levels"]]
        planned = float(np.mean([min(level, b.c[t]) for level in levels]))
        stop = (1 - p["stop"]) * planned
        if b.c[t] <= stop:
            continue
        lad = {"start": t, "stop": stop, "target": planned + p["half"] * (H - planned), "halved": False,
               "proceeds": 0.0, "first": None, "peak": 0.0,
               "tranches": [{"level": level, "filled": False, "cancelled": False, "order": None, "shares": 0.0}
                            for level in levels]}
        _set_orders(lad, b, t, p)
    if lad is not None:
        filled = [tr for tr in lad["tranches"] if tr["filled"]]
        if filled:
            lad["proceeds"] += sum(tr["shares"] for tr in filled) * _sell(b.c[-1])
            trades.append(Trade(b.symbol, lad["first"], n - 1, lad["proceeds"] / len(filled) - 1, "open at end"))
    return trades


def is_knife_day(b: Bars, t: int) -> bool:
    """Still making new lows on heavy volume: the day's low is the 20-day low, it closed down, and its volume is at
    least 1.5x the 20-day average."""
    return bool(b.l[t] <= b.low20[t] and b.c[t] < b.c[t - 1] and _ok(b.vol20[t]) and b.v[t] >= 1.5 * b.vol20[t])


def _set_orders(lad: dict, b: Bars, t: int, p: dict) -> None:
    """Tomorrow's order for each tranche still to buy: at the open when its level is at or above today's close,
    else a limit at its level; none at all after a knife day (a 20-day-low close on heavy volume)."""
    knife = p["knife"] and is_knife_day(b, t)
    for tr in lad["tranches"]:
        if tr["filled"] or tr["cancelled"] or lad["halved"]:
            tr["order"] = None
        elif knife:
            tr["order"] = None
        else:
            tr["order"] = "now" if tr["level"] >= b.c[t] else "limit"


# --- The settings ---------------------------------------------------------------------------------------------

TREND = {"on_deck": True, "stop_ma50_atr": 0.5}  # today's trend plan, unchanged
DIP_OLD = {"trigger": "oversold", "target": "ma20", "min_rr": 1.5, "hold": 10, "armed_days": 0}  # the A21 rule
# The chosen rebound (dip) plan and discount ladder; tracker/config.py holds the same numbers.
REBOUND = {"trigger": "drop", "target": "retrace", "need_intact": True, "floor_ma200": None, "drop_atr": 3.0,
           "drop_pct": 0.12, "armed_days": 5, "retrace": 0.5, "min_rr": 1.25, "hold": 10}
DISCOUNT = {"levels": (0.20, 0.30, 0.40), "stop": 0.25, "half": 0.5, "sell_part": 0.5, "breakeven": True,
            "trail_atr": 3.5, "hold": 252, "cooldown": 20, "max_depth": 0.60, "knife": False, "floor_ma200": None}
# The small grid: each setting moved one at a time around the chosen one. A robust choice sits on a plateau, so
# its neighbours do about as well; one that only works alone is a fit to noise.
REBOUND_GRID = {
    "drop_atr": [2.5, 3.0, 4.0], "drop_pct": [0.10, 0.12, 0.15], "armed_days": [0, 3, 5, 10],
    "retrace": [0.382, 0.5, 0.618], "min_rr": [1.0, 1.25, 1.5], "hold": [5, 10, 15], "need_intact": [False, True],
}
DISCOUNT_GRID = {
    "levels": [(0.15, 0.25, 0.35), (0.20, 0.30, 0.40), (0.25, 0.35, 0.45)], "stop": [0.20, 0.25, 0.30],
    "half": [0.33, 0.5, 0.75], "sell_part": [0.5, 1.0], "breakeven": [False, True], "trail_atr": [2.5, 3.5, 5.0],
    "hold": [126, 252], "cooldown": [20, 60], "max_depth": [0.45, 0.60, 1.0], "knife": [False, True],
}
TREND_GRID = {"stop_ma50_atr": [0.5, 1.0], "on_deck": [False, True]}
# The trend short; tracker/config.py holds the same numbers (SHORT_*).
SHORT = {"market": "any", "mode": "both", "rally_atr": 1.0, "stop_atr": 0.5, "break_factor": 0.999, "max_risk": 0.10,
         "target": "R", "target_r": 2.0, "trail": True}
SHORT_GRID = {
    "market": ["any", "weak"], "mode": ["both", "rally", "break"], "rally_atr": [0.5, 1.0, 2.0], "stop_atr": [0.25, 0.5, 1.0],
    "target": ["support", "R"], "target_r": [1.5, 2.0, 3.0], "trail": [False, True], "max_risk": [0.06, 0.10, 0.15],
}


def _pct_of(values: list[float]) -> float | None:
    return round(float(np.mean(values)) * 100, 2) if values else None


def summary(trades: list[Trade]) -> dict:
    """A plan type's record for the page: trades, win rate, average win, average loss and average return, each in
    percent (None without trades to average). A trade that didn't make money counts as a loss."""
    rets = [t.ret for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    return {
        "trades": len(rets),
        "win_rate_pct": round(len(wins) / len(rets) * 100, 2) if rets else None,
        "avg_win_pct": _pct_of(wins),
        "avg_loss_pct": _pct_of(losses),
        "avg_return_pct": _pct_of(rets),
    }


def write_stats(path: Path, bars: list[Bars], first, last) -> dict:
    """The chosen settings' summary per plan type, saved as JSON at `path` (see the module's notes)."""
    body = {
        "from": str(first)[:10],
        "to": str(last)[:10],
        "symbols": len(bars),
        "note": "Backtest of the chosen plan settings on today's watchlist (survivorship bias); not a prediction.",
        "plans": {
            "trend": summary(run_all(bars, run_trend, TREND, "trend").trades),
            "dip": summary(run_all(bars, run_dip, REBOUND, "rebound").trades),
            "discount": summary(run_all(bars, run_discount, DISCOUNT, "discount").trades),
            "short": summary(run_all(bars, run_short, SHORT, "short").trades),
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")
    return body


def run_all(bars: list[Bars], runner, params: dict, name: str) -> Result:
    result = Result(name, params)
    for b in bars:
        result.trades += runner(b, params)
    return result


def _fmt(stats: dict) -> str:
    if not stats["trades"]:
        return "0 trades"
    return (f"{stats['trades']:4d} trades · win {stats['win']:5.1%} · avg {stats['avg']:+6.2%} · median "
            f"{stats['median']:+6.2%} · hold {stats['hold']:5.1f} d · worst {stats['worst']:+6.1%}")


def sensitivity(bars: list[Bars], runner, chosen: dict, choices: dict, title: str) -> None:
    """Each setting moved one at a time around the chosen one ("*" marks the chosen value)."""
    print(f"\n== {title}: one setting at a time ==")
    for key, values in choices.items():
        for value in values:
            mark = "*" if chosen[key] == value else " "
            stats = run_all(bars, runner, chosen | {key: value}, title).stats()
            print(f"  {mark} {key}={value}: {_fmt(stats)}")


def table(results: dict[str, Result]) -> None:
    print("| Plan | Trades | Win rate | Average | Median | Avg hold (days) | Worst |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for name, r in results.items():
        s = r.stats()
        if not s["trades"]:
            print(f"| {name} | 0 | | | | | |")
            continue
        print(f"| {name} | {s['trades']} | {s['win']:.0%} | {s['avg']:+.1%} | {s['median']:+.1%} | {s['hold']:.0f} | "
              f"{s['worst']:+.1%} |")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python scripts/backtest_plans.py")
    parser.add_argument("--daily", type=Path, default=ROOT / "data" / "daily.parquet")
    parser.add_argument("--watchlist", type=Path, default=ROOT / "watchlist.toml")
    parser.add_argument("--fetch-years", type=int, default=0, help="download this many years from Yahoo first")
    parser.add_argument("--cache", type=Path, default=None, help="where --fetch-years saves the download")
    parser.add_argument("--quick", action="store_true", help="only the chosen settings, no grid")
    parser.add_argument("--last-years", type=float, default=0,
                        help="only the last this many years of the price file (2: the app's own 2-year window)")
    parser.add_argument("--write-stats", type=Path, default=None,
                        help="save each plan type's record (e.g. tracker/plan_stats.json) for the page")
    args = parser.parse_args(argv)

    symbols = watchlist_symbols(args.watchlist)
    path = args.daily
    if args.fetch_years:
        path = fetch_daily([*symbols, "QQQ"], args.fetch_years, args.cache or Path(f"daily_{args.fetch_years}y.parquet"))
    frames = load_daily(path)
    if args.last_years:
        frames = last_years(frames, args.last_years)
    set_weak_days(frames)
    bars = [indicators(s, frames[s]) for s in symbols if s in frames and len(frames[s]) > HIGH_DAYS + 20]
    first = min(b.dates[0] for b in bars)
    last = max(b.dates[-1] for b in bars)
    print(f"{len(bars)} symbols, {str(first)[:10]} to {str(last)[:10]} ({path})")

    if not args.quick:
        sensitivity(bars, run_trend, TREND, TREND_GRID, "Trend")
        sensitivity(bars, run_dip, REBOUND, REBOUND_GRID, "Dip (rebound)")
        sensitivity(bars, run_discount, DISCOUNT, DISCOUNT_GRID, "Discount")
        sensitivity(bars, run_short, SHORT, SHORT_GRID, "Trend short")
    print("\n== Chosen settings ==")
    table({
        "Trend (unchanged)": run_all(bars, run_trend, TREND, "trend"),
        "Dip, old rule (A21)": run_all(bars, run_dip, DIP_OLD, "dip"),
        "Dip, new rebound rule": run_all(bars, run_dip, REBOUND, "rebound"),
        "Discount ladder": run_all(bars, run_discount, DISCOUNT, "discount"),
        "Trend short": run_all(bars, run_short, SHORT, "short"),
        "Trend short, rally only": run_all(bars, run_short, SHORT | {"mode": "rally"}, "short"),
        "Trend short, break only": run_all(bars, run_short, SHORT | {"mode": "break"}, "short"),
    })
    if args.write_stats:
        write_stats(args.write_stats, bars, first, last)
        print(f"Saved the plan stats to {args.write_stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
