"""Best buys: one combined 0-100 ranking from six components, each 0-100 with plain-English reasons.

Trend (the trend score), Value (forward P/E rank and PEG), Quality (margin, free cash flow, debt), Analysts
(rating and upside to the target), Resilience (today and the past month against the Nasdaq) and News (the trend
score's sentiment). A component without data is n/a and the total reweights over the rest; with fewer than
BEST_MIN_COMPONENTS it is n/a too. Pure functions: no network, every input passed in.
"""

from collections.abc import Iterable, Mapping

import pandas as pd

from tracker.config import (
    ANALYST_MIN_COUNT,
    ANALYST_PARTS,
    ANALYST_RATING_BEST,
    ANALYST_RATING_WORST,
    ANALYST_UPSIDE_FULL,
    BEST_MIN_COMPONENTS,
    BEST_PICKS,
    BEST_WEIGHTS,
    PEG_BEST,
    PEG_WORST,
    QUALITY_DEBT_BEST,
    QUALITY_DEBT_WORST,
    QUALITY_MARGIN_FULL,
    RESILIENCE_MONTH_FULL,
    RESILIENCE_PARTS,
    RESILIENCE_TODAY_FULL,
    RET_1M_DAYS,
    SENTIMENT_WINDOW_HOURS,
    VALUE_PARTS,
)
from tracker.scoring import LITTLE_NEWS, TrendResult

LABELS = {
    "trend": "Trend",
    "value": "Value",
    "quality": "Quality",
    "analysts": "Analysts",
    "resilience": "Resilience",
    "news": "News",
}
NO_DATA = "no data"
ETF_NO_DATA = "no data (ETF)"
MINUS = "−"
RATING_WORDS = ((1.5, "Strong buy"), (2.5, "Buy"), (3.5, "Hold"), (4.5, "Underperform"), (float("inf"), "Sell"))

# --- Formatting -------------------------------------------------------------------------------


def signed_pct(value: float, digits: int = 1) -> str:
    """+2.3% or −3.4% (a true minus sign); zero shows as +0.0%."""
    text = f"{abs(value) * 100:.{digits}f}%"
    return f"{MINUS if round(value * 100, digits) < 0 else '+'}{text}"


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def dollars(value: float) -> str:
    """$335 for a price of 100 or more, $42.50 under that."""
    return f"${value:,.0f}" if abs(value) >= 100 else f"${value:,.2f}"


def big_dollars(value: float) -> str:
    """+$72.8B, −$450M: signed and in billions or millions."""
    sign = MINUS if value < 0 else "+"
    size = abs(value)
    if size >= 1e9:
        return f"{sign}${size / 1e9:.1f}B"
    return f"{sign}${size / 1e6:.0f}M"


def rating_word(mean: float) -> str:
    """Yahoo's 1-5 recommendation mean in words: 1 Strong buy ... 5 Sell."""
    return next(word for upper, word in RATING_WORDS if mean < upper)


# --- Scales -------------------------------------------------------------------------------------


def linear(value: float, best: float, worst: float) -> float:
    """0-100: 100 at `best` or beyond, 0 at `worst` or beyond, a straight line in between."""
    return min(max((value - worst) / (best - worst), 0.0), 1.0) * 100


def _blend(parts: dict[str, float | None], weights: Mapping[str, float]) -> float | None:
    """The weighted mean of the parts that are present, reweighted; None when none is."""
    present = {key: score for key, score in parts.items() if score is not None}
    if not present:
        return None
    total_weight = sum(weights[key] for key in present)
    return sum(weights[key] * score for key, score in present.items()) / total_weight


def pe_ranks(pes: Mapping[str, float | None]) -> dict[str, tuple[float, int, int]]:
    """For each positive forward P/E: (score, place, count). Cheaper scores higher: the cheapest 100, the dearest 0,
    ties share their average; a lone one scores 50. `place` 1 is the cheapest ("3rd cheapest of 17")."""
    valid = {symbol: pe for symbol, pe in pes.items() if pe is not None and pe > 0}
    count = len(valid)
    if not count:
        return {}
    series = pd.Series(valid, dtype=float)
    average = series.rank(method="average")
    places = series.rank(method="min")
    return {
        symbol: (50.0 if count == 1 else float((count - average[symbol]) / (count - 1) * 100), int(places[symbol]), count)
        for symbol in valid
    }


def month_return(frame: pd.DataFrame | None, days: int = RET_1M_DAYS) -> float | None:
    """The return over the last `days` sessions of adjusted closes; None with too little history."""
    if frame is None:
        return None
    closes = frame["adj_close"].dropna()
    if len(closes) < days + 1:
        return None
    return float(closes.iloc[-1]) / float(closes.iloc[-1 - days]) - 1


# --- Components -----------------------------------------------------------------------------------


def component(key: str, score: float | None, reasons: list[str], na: str = "") -> dict:
    """One component before weighting: n/a (with `na` saying why) when score is None."""
    return {
        "key": key,
        "label": LABELS[key],
        "score": score,
        "reasons": reasons[:3],
        "na": (na or NO_DATA) if score is None else "",
    }


def trend_part(r: TrendResult) -> dict:
    """The trend score as it stands, with its averages and returns in words (the news has its own component)."""
    phrases = [p for p in r.reason.split(" · ") if p and not p.startswith("news ") and p != LITTLE_NEWS]
    reasons = [f"Trend score {r.total:.0f}: {phrases[0]}" if phrases else f"Trend score {r.total:.0f}"]
    if len(phrases) > 1:
        reasons.append(" · ".join(phrases[1:]))
    return component("trend", r.total, reasons)


def value_part(pe: float | None, pe_rank: tuple[float, int, int] | None, peg: float | None, etf: bool = False,
               trailing_pe: float | None = None) -> dict:
    """Forward P/E rank (cheaper higher) and PEG (≤1 is 100, ≥3 is 0). A missing or non-positive part is skipped."""
    if etf:
        return component("value", None, [], ETF_NO_DATA)
    reasons = []
    pe_score = None
    if pe_rank is not None:
        pe_score, place, count = pe_rank
        reasons.append(f"Forward P/E {pe:.1f} — {ordinal(place)} cheapest of {count}")
    elif pe is not None:
        reasons.append("Forward P/E negative (losses expected)")
    peg_score = None
    if peg is not None and peg > 0:
        peg_score = linear(peg, PEG_BEST, PEG_WORST)
        reasons.append(f"PEG {peg:.1f}")
    elif peg is not None:
        reasons.append("PEG negative (earnings shrinking)")
    if trailing_pe is not None and trailing_pe > 0 and len(reasons) < 3:
        reasons.append(f"Trailing P/E {trailing_pe:.1f}")
    score = _blend({"pe": pe_score, "peg": peg_score}, VALUE_PARTS)
    return component("value", score, reasons if score is not None else [])


def quality_part(margin: float | None, fcf: float | None, debt_to_equity: float | None, etf: bool = False) -> dict:
    """The mean of the parts present: margin (≥25% is 100, ≤0 is 0), free cash flow (above 0 is 100) and
    debt/equity (≤50 is 100, ≥200 is 0, in Yahoo's percent)."""
    if etf:
        return component("quality", None, [], ETF_NO_DATA)
    parts, reasons = [], []
    if margin is not None:
        parts.append(linear(margin, QUALITY_MARGIN_FULL, 0.0))
        reasons.append(f"Profit margin {margin * 100:.1f}%")
    if fcf is not None:
        parts.append(100.0 if fcf > 0 else 0.0)
        reasons.append(f"Free cash flow {big_dollars(fcf)}")
    if debt_to_equity is not None:
        parts.append(linear(debt_to_equity, QUALITY_DEBT_BEST, QUALITY_DEBT_WORST))
        reasons.append(f"Debt/equity {debt_to_equity:.0f}%")
    return component("quality", sum(parts) / len(parts) if parts else None, reasons)


def analysts_part(mean: float | None, count: float | None, target: float | None, price: float | None,
                  etf: bool = False) -> dict:
    """Rating (1.0 is 100, 3.0 is 0; 60%) and upside to the mean target (≥30% is 100, ≤0 is 0; 40%).
    n/a with fewer than ANALYST_MIN_COUNT analysts."""
    if etf:
        return component("analysts", None, [], ETF_NO_DATA)
    n = int(count or 0)
    if n < ANALYST_MIN_COUNT:
        return component("analysts", None, [], "no analyst coverage" if n == 0 else f"only {n} analyst{'s' * (n != 1)}")
    rating = None if mean is None else linear(mean, ANALYST_RATING_BEST, ANALYST_RATING_WORST)
    upside = None if target is None or not price else target / price - 1
    upside_score = None if upside is None else linear(upside, ANALYST_UPSIDE_FULL, 0.0)
    score = _blend({"rating": rating, "upside": upside_score}, ANALYST_PARTS)
    if score is None:
        return component("analysts", None, [])
    head = f"Analysts: {mean:.1f} ({rating_word(mean)}) from {n}" if mean is not None else f"Analysts: {n}"
    tail = "" if upside is None else f", target {dollars(target)} = {signed_pct(upside, 0)} upside"
    return component("analysts", score, [head + tail])


def resilience_part(move: float | None, bench_move: float | None, ret_1m: float | None,
                    bench_1m: float | None) -> dict:
    """Today's move against the Nasdaq's (+3pp or better is 100, −3pp or worse 0; 60%) and the past month's
    (±15pp; 40%). A part missing either side is skipped."""
    parts, reasons = {"today": None, "month": None}, []
    if move is not None and bench_move is not None:
        gap = move - bench_move
        parts["today"] = linear(gap, RESILIENCE_TODAY_FULL, -RESILIENCE_TODAY_FULL)
        if signed_pct(move) == signed_pct(bench_move):
            word = "Level with the Nasdaq today"
        elif gap > 0:
            word = "Held up today" if bench_move < 0 else "Ahead of the Nasdaq today"
        else:
            word = "Lagged today"
        reasons.append(f"{word}: {signed_pct(move)} vs Nasdaq {signed_pct(bench_move)}")
    if ret_1m is not None and bench_1m is not None:
        parts["month"] = linear(ret_1m - bench_1m, RESILIENCE_MONTH_FULL, -RESILIENCE_MONTH_FULL)
        reasons.append(f"Past month: {signed_pct(ret_1m)} vs Nasdaq {signed_pct(bench_1m)}")
    return component("resilience", _blend(parts, RESILIENCE_PARTS), reasons)


def news_part(r: TrendResult) -> dict:
    """The trend score's sentiment component: neutral 50 with too few headlines."""
    plural = "s" * (r.headline_count != 1)
    if r.news_word == LITTLE_NEWS:
        line = f"Little news: {r.headline_count} headline{plural} in {SENTIMENT_WINDOW_HOURS} hours (neutral)"
    else:
        line = f"News {r.news_word}: {r.headline_count} headline{plural} in {SENTIMENT_WINDOW_HOURS} hours"
    return component("news", r.sentiment, [line])


# --- The total ------------------------------------------------------------------------------------


def combine(components: list[dict]) -> dict:
    """The weighted mean over the components with a score, reweighted (BEST_WEIGHTS); n/a below
    BEST_MIN_COMPONENTS. Each component gains its weight, its share of the total and the points it adds;
    `top` is the first reason of the two components adding the most."""
    present = [c for c in components if c["score"] is not None]
    enough = len(present) >= BEST_MIN_COMPONENTS
    weight_sum = sum(BEST_WEIGHTS[c["key"]] for c in present)
    shown = []
    for c in components:
        weight = BEST_WEIGHTS[c["key"]]
        share = weight / weight_sum if enough and c["score"] is not None else None
        shown.append(c | {"weight": weight, "share": share, "points": None if share is None else share * c["score"]})
    if not enough:
        note = f"Only {len(present)} of {len(components)} parts have data: too few to score"
        return {"total": None, "note": note, "available": len(present), "components": shown, "top": []}
    note = "" if len(present) == len(components) else f"Reweighted over the {len(present)} parts with data"
    ranked = sorted((c for c in shown if c["points"] is not None and c["reasons"]), key=lambda c: -c["points"])
    return {
        "total": sum(c["points"] for c in shown if c["points"] is not None),
        "note": note,
        "available": len(present),
        "components": shown,
        "top": [c["reasons"][0] for c in ranked[:2]],
    }


def score_best(
    results: Iterable[TrendResult],
    kinds: Mapping[str, str],
    fundamentals: Mapping[str, Mapping],
    prices: Mapping[str, float | None],
    moves: Mapping[str, float | None],
    month_returns: Mapping[str, float | None],
    bench_move: float | None,
    bench_1m: float | None,
) -> dict[str, dict]:
    """Best buys for every ranked, non-leveraged trend row, by symbol. The forward P/E rank is among those
    rows' stocks. `prices` is the latest price per symbol (for the upside to the analysts' target)."""
    rows = [r for r in results if r.status == "ranked" and kinds.get(r.symbol) != "leveraged"]
    funds = {r.symbol: dict(fundamentals.get(r.symbol) or {}) for r in rows}
    stocks = [r.symbol for r in rows if kinds.get(r.symbol) == "stock"]
    ranks = pe_ranks({s: funds[s].get("forward_pe") for s in stocks})
    best = {}
    for r in rows:
        f = funds[r.symbol]
        etf = kinds.get(r.symbol) != "stock"
        price = prices.get(r.symbol) or r.price
        parts = [
            trend_part(r),
            value_part(f.get("forward_pe"), ranks.get(r.symbol), f.get("peg"), etf, f.get("trailing_pe")),
            quality_part(f.get("profit_margin"), f.get("free_cashflow"), f.get("debt_to_equity"), etf),
            analysts_part(f.get("rec_mean"), f.get("analyst_count"), f.get("target_mean"), price, etf),
            resilience_part(moves.get(r.symbol), bench_move, month_returns.get(r.symbol), bench_1m),
            news_part(r),
        ]
        best[r.symbol] = combine(parts)
    return best


def best_picks(best: Mapping[str, dict], count: int = BEST_PICKS) -> list[str]:
    """The `count` symbols with the highest Best buys total; ties keep their order, n/a never counts."""
    scored = [(symbol, b["total"]) for symbol, b in best.items() if b and b.get("total") is not None]
    return [symbol for symbol, _ in sorted(scored, key=lambda item: -item[1])[:count]]
