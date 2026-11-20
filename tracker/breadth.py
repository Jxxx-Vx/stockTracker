"""Market breadth: how many stocks, sizes and sectors take part in the market's move, and what VIX is doing.

Pure functions over the daily frames fetch downloads with the benchmarks (config.BREADTH_SYMBOLS); none of these
symbols is ever scored or traded. Every metric is None ("n/a") when its symbols are missing or too short.

The overall label is a small point rule; each signal with data adds its points:

    participation   RSP vs SPY, 20 sessions:   Broad +1 (>= -1pp), Narrow -1 (< -3pp), Mixed 0
    small caps      IWM vs SPY, 20 sessions:   +1 (>= -1pp), -1 (< -3pp), 0 in between
    sectors         above their 50-day:        +1 at 7 of 11 or more, -1 at 4 of 11 or fewer, 0 in between
    VIX trend       VIX vs its 10-day average: falling +1, rising -1
    VIX term        VIX9D / VIX3M:             above 1.0 "Stress (inverted)" -1, else "Normal" 0

Healthy at +2 or more, Weak at -2 or less, Mixed in between; Unknown when fewer than 3 signals have data.
"""

from collections.abc import Mapping

import pandas as pd

from tracker.config import (
    BREADTH_BROAD_FROM,
    BREADTH_DAYS,
    BREADTH_EQUAL_WEIGHT,
    BREADTH_HEALTHY_FROM,
    BREADTH_MA_DAYS,
    BREADTH_MIN_SIGNALS,
    BREADTH_NARROW_BELOW,
    BREADTH_SECTORS,
    BREADTH_SECTORS_SHOWN,
    BREADTH_SECTORS_STRONG_FROM,
    BREADTH_SECTORS_WEAK_TO,
    BREADTH_SMALL_CAPS,
    BREADTH_TERM_STRESS_ABOVE,
    BREADTH_VIX_AVG_DAYS,
    BREADTH_VIX_LONG,
    BREADTH_VIX_SHORT,
    BREADTH_WEAK_TO,
)

MARKET = "SPY"
VIX = "^VIX"
STRESS = "Stress (inverted)"
NORMAL = "Normal"
NA = "n/a"


def _closes(daily: pd.DataFrame | None, column: str = "adj_close") -> pd.Series:
    if daily is None or column not in daily:
        return pd.Series(dtype=float)
    return daily[column].dropna().astype(float)


# --- The metrics ------------------------------------------------------------------------------------------------


def relative_return(asset: pd.DataFrame | None, market: pd.DataFrame | None, days: int = BREADTH_DAYS) -> float | None:
    """The asset's return over the last `days` sessions minus the market's, on the dates both have.

    None with fewer than days + 1 shared closes.
    """
    both = pd.concat([_closes(asset), _closes(market)], axis=1, join="inner").dropna()
    if len(both) <= days:
        return None
    first, last = both.iloc[-1 - days], both.iloc[-1]
    return float(last.iloc[0] / first.iloc[0] - 1) - float(last.iloc[1] / first.iloc[1] - 1)


def participation(rel: float | None) -> str | None:
    """Broad when the equal-weight S&P keeps within 1pp of the S&P, Narrow when it trails by more than 3pp."""
    if rel is None:
        return None
    if rel >= BREADTH_BROAD_FROM:
        return "Broad"
    return "Narrow" if rel < BREADTH_NARROW_BELOW else "Mixed"


def above_ma(daily: pd.DataFrame | None, days: int = BREADTH_MA_DAYS) -> bool | None:
    """Whether the last close is above the average of the last `days` closes; None when it has fewer."""
    closes = _closes(daily)
    if len(closes) < days:
        return None
    return bool(closes.iloc[-1] > closes.iloc[-days:].mean())


def day_change(daily: pd.DataFrame | None) -> float | None:
    """The last close against the one before it; None with fewer than two."""
    closes = _closes(daily)
    if len(closes) < 2:
        return None
    return float(closes.iloc[-1] / closes.iloc[-2] - 1)


def sector_rows(daily: Mapping[str, pd.DataFrame]) -> list[dict]:
    """Each sector ETF's name, today's change, 20-session return relative to SPY and whether it is above its 50-day."""
    return [
        {
            "symbol": symbol,
            "name": name,
            "change": day_change(daily.get(symbol)),
            "rel_20d": relative_return(daily.get(symbol), daily.get(MARKET)),
            "above_50": above_ma(daily.get(symbol)),
        }
        for symbol, name in BREADTH_SECTORS.items()
    ]


def _ends(rows: list[dict], key: str) -> tuple[list[str], list[str]]:
    """The top and bottom BREADTH_SECTORS_SHOWN symbols by `key`, best first and worst first; rows without it skipped."""
    ranked = sorted((r for r in rows if r[key] is not None), key=lambda r: r[key], reverse=True)
    shown = min(BREADTH_SECTORS_SHOWN, len(ranked) // 2)  # never the same sector in both lists
    return [r["symbol"] for r in ranked[:shown]], [r["symbol"] for r in ranked[::-1][:shown]]


def sectors(daily: Mapping[str, pd.DataFrame]) -> dict:
    """The sector count above the 50-day (of those with data), and today's and the 20-day leaders and laggards."""
    rows = sector_rows(daily)
    known = [r["above_50"] for r in rows if r["above_50"] is not None]
    leaders_today, laggards_today = _ends(rows, "change")
    leaders_20d, laggards_20d = _ends(rows, "rel_20d")
    return {
        "above": sum(known) if known else None,
        "total": len(known),
        "rows": rows,
        "leaders_today": leaders_today,
        "laggards_today": laggards_today,
        "leaders_20d": leaders_20d,
        "laggards_20d": laggards_20d,
    }


def vix_trend(vix: pd.DataFrame | None, days: int = BREADTH_VIX_AVG_DAYS) -> dict:
    """VIX against the average of its last `days` closes (today's included): rising above it, falling below."""
    closes = _closes(vix, "close")
    if len(closes) < days:
        return {"vix": None, "avg": None, "direction": None}
    last, avg = float(closes.iloc[-1]), float(closes.iloc[-days:].mean())
    direction = "rising" if last > avg else "falling" if last < avg else "flat"
    return {"vix": last, "avg": avg, "direction": direction}


def term_structure(short: pd.DataFrame | None, long: pd.DataFrame | None) -> dict:
    """VIX9D / VIX3M: above 1.0 the near term is priced above the far, "Stress (inverted)"; else "Normal"."""
    near, far = _closes(short, "close"), _closes(long, "close")
    if near.empty or far.empty or far.iloc[-1] <= 0:
        return {"vix9d": None, "vix3m": None, "ratio": None, "label": None}
    ratio = float(near.iloc[-1] / far.iloc[-1])
    return {
        "vix9d": float(near.iloc[-1]),
        "vix3m": float(far.iloc[-1]),
        "ratio": ratio,
        "label": STRESS if ratio > BREADTH_TERM_STRESS_ABOVE else NORMAL,
    }


# --- The point rule ----------------------------------------------------------------------------------------------


def relative_points(rel: float | None) -> int | None:
    """+1 within 1pp of SPY or ahead, -1 more than 3pp behind, 0 in between; None without data."""
    if rel is None:
        return None
    return 1 if rel >= BREADTH_BROAD_FROM else -1 if rel < BREADTH_NARROW_BELOW else 0


def sector_points(above: int | None, total: int) -> int | None:
    """+1 at 7 of 11 above the 50-day or more, -1 at 4 of 11 or fewer (scaled when sectors are missing)."""
    if above is None or total == 0:
        return None
    count = len(BREADTH_SECTORS)
    if above * count >= BREADTH_SECTORS_STRONG_FROM * total:
        return 1
    return -1 if above * count <= BREADTH_SECTORS_WEAK_TO * total else 0


def vix_points(direction: str | None) -> int | None:
    return None if direction is None else {"falling": 1, "rising": -1}.get(direction, 0)


def term_points(label: str | None) -> int | None:
    return None if label is None else -1 if label == STRESS else 0


def breadth_label(points: list[int | None]) -> tuple[str, int]:
    """(label, total points): Healthy at +2 or more, Weak at -2 or less, Mixed between, Unknown under 3 signals."""
    known = [p for p in points if p is not None]
    total = sum(known)
    if len(known) < BREADTH_MIN_SIGNALS:
        return "Unknown", total
    if total >= BREADTH_HEALTHY_FROM:
        return "Healthy", total
    return ("Weak" if total <= BREADTH_WEAK_TO else "Mixed"), total


# --- Words -------------------------------------------------------------------------------------------------------


def _pp(rel: float) -> str:
    return f"{rel * 100:+.1f} pp".replace("-", "−")


def _pts(points: int | None) -> str:
    """The points a signal adds, e.g. " (+1)", " (−1)", " (0)"."""
    return "" if points is None else f" ({points:+d})".replace("-", "−") if points else " (0)"


def _reasons(b: dict, points: dict) -> list[str]:
    part, small, sec, vix, term = b["participation"], b["small_caps"], b["sectors"], b["vix_trend"], b["term"]
    lines = [
        f"Participation: equal-weight S&P (RSP) {_pp(part['rel'])} vs S&P over {BREADTH_DAYS} sessions, "
        f"{part['label']}{_pts(points['participation'])}"
        if part["rel"] is not None
        else f"Participation: {NA} (no RSP or SPY prices)",
        f"Small caps: Russell 2000 (IWM) {_pp(small['rel'])} vs S&P over {BREADTH_DAYS} sessions"
        f"{_pts(points['small_caps'])}"
        if small["rel"] is not None
        else f"Small caps: {NA} (no IWM or SPY prices)",
        f"Sectors: {sec['above']} of {sec['total']} above their 50-day average{_pts(points['sectors'])}"
        if sec["above"] is not None
        else f"Sectors: {NA} (no sector ETF prices)",
        f"VIX {vix['vix']:.1f} vs its {BREADTH_VIX_AVG_DAYS}-day average {vix['avg']:.1f}: {vix['direction']}"
        f"{_pts(points['vix_trend'])}"
        if vix["direction"] is not None
        else f"VIX trend: {NA} (no VIX prices)",
        f"VIX term structure: 9-day / 3-month {term['ratio']:.2f}, {term['label']}{_pts(points['term'])}"
        if term["label"] is not None
        else f"VIX term structure: {NA} (no VIX9D or VIX3M prices)",
    ]
    if b["label"] == "Unknown":
        lines.append(f"Breadth: Unknown, fewer than {BREADTH_MIN_SIGNALS} signals have data")
    else:
        lines.append(
            f"Breadth points {b['points']:+d}: {b['label']} ".replace("-", "−")
            + f"(Healthy at +{BREADTH_HEALTHY_FROM} or more, Weak at −{-BREADTH_WEAK_TO} or less)"
        )
    return lines


def breadth_line(b: dict) -> str:
    """The header part, e.g. "Breadth: Weak · Narrow · 3/11 sectors > 50-day · VIX rising · term inverted"."""
    sec, vix, term = b["sectors"], b["vix_trend"]["direction"], b["term"]["label"]
    parts = [
        f"Breadth: {b['label'] if b['label'] != 'Unknown' else NA}",
        b["participation"]["label"] or f"participation {NA}",
        f"{sec['above']}/{sec['total']} sectors > 50-day" if sec["above"] is not None else f"sectors {NA}",
        f"VIX {vix or NA}",
        f"term {'inverted' if term == STRESS else 'normal' if term == NORMAL else NA}",
    ]
    return " · ".join(parts)


def market_breadth(daily: Mapping[str, pd.DataFrame]) -> dict:
    """Every breadth metric, the points each adds, the overall label, the header line and the reason lines.

    Plain floats, ints, strings, lists and None only, so it is strict JSON as it stands.
    """
    rel_rsp = relative_return(daily.get(BREADTH_EQUAL_WEIGHT), daily.get(MARKET))
    rel_iwm = relative_return(daily.get(BREADTH_SMALL_CAPS), daily.get(MARKET))
    b = {
        "participation": {"rel": rel_rsp, "label": participation(rel_rsp)},
        "small_caps": {"rel": rel_iwm},
        "sectors": sectors(daily),
        "vix_trend": vix_trend(daily.get(VIX)),
        "term": term_structure(daily.get(BREADTH_VIX_SHORT), daily.get(BREADTH_VIX_LONG)),
    }
    points = {
        "participation": relative_points(rel_rsp),
        "small_caps": relative_points(rel_iwm),
        "sectors": sector_points(b["sectors"]["above"], b["sectors"]["total"]),
        "vix_trend": vix_points(b["vix_trend"]["direction"]),
        "term": term_points(b["term"]["label"]),
    }
    b["label"], b["points"] = breadth_label(list(points.values()))
    b["signal_points"] = points
    b["line"] = breadth_line(b)
    b["reasons"] = _reasons(b, points)
    return b
