"""Your position: how many shares of a plan to buy with your own money, and what it does at each level. Pure
functions; tracker.dashboard puts the result on each plan of a ticker's detail as plan["mine"].

The numbers come from "My position sizing" in data/settings.json (tracker.settings.sizing): the account size, the
max per stock (% of the account) and the risk per trade (% of the account lost if the stop is hit). They are about
the user's real money; the simulated accounts keep their own 15% risk.

- The total is the smaller of max per stock × account and the risk budget ÷ the risk per share to the stop, in
  whole shares. With "scale for market" on, both are scaled by the Rules account's factors (tracker.regime): the
  market mood (Risk-on 1×, Mixed 0.6×, Risk-off 0.4×) times the ticker's volatility (High 0.7×, Extreme 0.4×).
- A discount ladder splits it into its three tranches, as evenly as whole shares allow (the extra shares go to the
  later, cheaper tranches); a tranche that is already buyable fills at today's price, the rest at their levels.
- Every fill pays the app's SLIPPAGE (0.05%) each way, so the break-even sits a little above the average cost.
- P&L at the stop (the worst case), at the target (day and dip plans), and for a discount ladder at "sell half"
  (half sold there, the rest marked at that price) and with the rest sold at the old 52-week high. Each in dollars
  and as a share of the position (what was paid, slippage included) and of the account.
- The expected result uses the plan type's backtest record in tracker/plan_stats.json (scripts/backtest_plans.py
  --write-stats): the average return × the money put in. It is a historical estimate on today's watchlist, which
  survivorship flatters, never a prediction. Day plans have no record yet.
- A short (plan side "short") is sized the same way with the risk turned over: (stop − entry) a share, the stop
  above. Its cost is the cash reserve, 100% of its value (no leverage), capped by max per stock. It gains as the
  price falls: the P&L at the stop is the loss, at the target (where it is covered) the gain. The trend short's
  past results are the backtest's "short" record.
"""

import json
import math
from collections.abc import Mapping
from pathlib import Path

from tracker.config import DISCOUNT_PART_SOLD, SHORT_REGIME_FACTORS, SLIPPAGE, VOLATILITY_RISK_FACTORS
from tracker.regime import UNKNOWN, mood_factor, mood_of

STATS_FILE = Path(__file__).resolve().parent / "plan_stats.json"
HINT = "Set your account size in Settings to see shares"
NO_HISTORY = "Past results for this plan type: no history yet"
SIZED_STATUSES = ("ok", "wait")  # a skip says don't trade it, so it isn't sized
ORDER_WORDS = {"market": "at about", "limit": "at", "trigger": "above", "close_above": "on a close above"}
STATS_TYPES = {"trend": "trend", "dip": "dip", "discount": "discount", "short": "short"}  # plan type → its key
SHORT_WORDS = {"market": "now at about", "limit": "at", "trigger": "below"}
MINUS = "−"
_EPS = 1e-9


# --- formats ------------------------------------------------------------------------------------------------------


def _price(value: float) -> str:
    """$295.99"""
    return f"${value:,.2f}"


def _dollars(value: float, signed: bool = False) -> str:
    """Whole dollars: "$4,570", or signed "+$1,234" / "−$3,500"."""
    text = f"${abs(value):,.0f}"
    if not signed or round(value) == 0:
        return text
    return f"{'+' if value > 0 else MINUS}{text}"


def _pct(value: float, signed: bool = True) -> str:
    """A percentage number (6.56) as "+6.6%"."""
    text = f"{abs(value):.1f}%"
    return f"{'+' if value > 0 else MINUS}{text}" if signed and round(value, 1) != 0 else text


def _whole(value: float) -> str:
    return f"${value:,.0f}"


def _math_line(prefs, account, factor, factor_words, average, stop, total, limited_by, cap) -> str:
    """How the share count was reached, in words: the risk budget, the market scaling, the risk per share, and
    with scaling on, what the same settings buy without it."""
    risk_pct, max_pct = prefs["risk_per_trade_pct"], prefs["max_per_stock_pct"]
    budget = account * risk_pct / 100
    per_share = average * (1 + SLIPPAGE) - stop * (1 - SLIPPAGE)
    line = f"Risk {risk_pct:g}% of {_whole(account)} = {_whole(budget)}"
    if factor_words:
        line += f" × {factor:.2f} for the market ({' · '.join(factor_words)}) = {_whole(budget * factor)}"
    line += (f" ÷ ${per_share:,.2f} lost per share at the stop (average ${average:,.2f} to ${stop:,.2f})"
             f" = {math.floor(budget * factor / per_share + _EPS) if per_share > 0 else 0} shares.")
    if limited_by != "risk":
        line += f" Max per stock ({max_pct:g}%{', scaled' if factor_words else ''}) caps it at {_whole(cap)}: {total} shares."
    if factor_words and per_share > 0:
        plain = min(math.floor(budget / per_share + _EPS), math.floor(account * max_pct / 100 / average + _EPS))
        line += (f" Without the market scaling: {plain} shares (~{_whole(plain * average)}),"
                 f" worst about −{_whole(min(budget, plain * per_share))}.")
    return line


def _finite(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


# --- inputs -------------------------------------------------------------------------------------------------------


def market_scale(meta: Mapping, symbol: str) -> tuple[float, list[str]]:
    """The Rules account's scaling for a buy of `symbol` today: (mood factor × volatility factor, the factors under
    1 in words, e.g. ["0.4× for Risk-off", "0.4× for Extreme volatility"]). An unknown mood or volatility is 1×."""
    mood = mood_of(meta)
    by_mood = mood_factor(mood)
    vol = (meta.get("volatility") or {}).get(symbol)
    label = vol.get("label") if isinstance(vol, dict) else None
    by_vol = VOLATILITY_RISK_FACTORS.get(label, 1.0)
    words = []
    if by_mood < 1 and mood != UNKNOWN:
        words.append(f"{by_mood:g}× for {mood}")
    if by_vol < 1:
        words.append(f"{by_vol:g}× for {label} volatility")
    return round(by_mood * by_vol, 4), words


def short_scale(meta: Mapping, symbol: str) -> tuple[float, list[str]]:
    """The Rules account's scaling for a short of `symbol` today: the short factor of the mood (Risk-off 1×, Mixed
    0.6×, Risk-on 0×: no shorts; an unknown mood 0×) times the ticker's volatility factor, with the factors under
    1 in words."""
    mood = mood_of(meta)
    by_mood = SHORT_REGIME_FACTORS.get(mood, 0.0)
    vol = (meta.get("volatility") or {}).get(symbol)
    label = vol.get("label") if isinstance(vol, dict) else None
    by_vol = VOLATILITY_RISK_FACTORS.get(label, 1.0)
    words = []
    if by_mood < 1:
        words.append(f"{by_mood:g}× for shorts on a{'n' if mood[:1] in 'AEIOU' else ''} {mood} market")
    if by_vol < 1:
        words.append(f"{by_vol:g}× for {label} volatility")
    return round(by_mood * by_vol, 4), words


def load_stats(path: Path = STATS_FILE) -> dict:
    """tracker/plan_stats.json as written by the backtest; {} when it is missing or unreadable."""
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def _record(stats: Mapping | None, style: str) -> dict | None:
    """The plan type's backtest record, when it is complete and has trades."""
    key = STATS_TYPES.get(style)
    row = ((stats or {}).get("plans") or {}).get(key) if key else None
    if not isinstance(row, dict):
        return None
    keys = ("trades", "win_rate_pct", "avg_win_pct", "avg_loss_pct", "avg_return_pct")
    if not all(_finite(row.get(k)) for k in keys) or row["trades"] <= 0:
        return None
    return {k: row[k] for k in keys}


def _sizable(plan: Mapping) -> bool:
    entry, stop = plan.get("entry"), plan.get("stop")
    return plan.get("status") in SIZED_STATUSES and _finite(entry) and _finite(stop) and 0 < stop < entry


def _steps(plan: Mapping) -> list[dict]:
    """Where the buys fill: a discount ladder's three tranches (today's price for those buyable now), else the
    plan's one entry."""
    ladder = plan.get("ladder")
    price = (plan.get("inputs") or {}).get("price")
    if plan.get("style") == "discount" and ladder and _finite(price):
        return [{"n": t["n"], "price": float(price) if t["now"] else float(t["level"]), "now": bool(t["now"])}
                for t in ladder]
    return [{"n": 1, "price": float(plan["entry"]), "now": plan.get("order") == "market"}]


def _split(total: int, parts: int) -> list[int]:
    """`total` shares over `parts` steps as evenly as whole shares allow, the extra ones last: 46 → 15, 15, 16."""
    base, extra = divmod(total, parts)
    return [base + (1 if i >= parts - extra else 0) for i in range(parts)]


# --- the position -------------------------------------------------------------------------------------------------


def position(plan: Mapping, prefs: Mapping, *, scale: tuple[float, list[str]] = (1.0, []),
             stats: Mapping | None = None) -> dict | None:
    """"Your position" for one plan (see the module's notes); None when the plan has no levels to size (no buy, no
    plan, a skip), {"hint": HINT} until the account size is set."""
    if plan.get("side") == "short":
        return _short_position(plan, prefs, scale=scale, stats=stats)
    if not _sizable(plan):
        return None
    account = prefs.get("account_size")
    if not _finite(account) or account <= 0:
        return {"hint": HINT}
    factor, factor_words = scale if prefs.get("scale_for_market", True) else (1.0, [])
    stop = float(plan["stop"])
    steps = _steps(plan)
    prices = [s["price"] for s in steps]
    risk_budget = account * prefs["risk_per_trade_pct"] / 100 * factor
    cap = account * prefs["max_per_stock_pct"] / 100 * factor

    def cost_of(shares):
        return sum(n * p for n, p in zip(shares, prices))

    def loss_of(shares):
        return sum(n * (p * (1 + SLIPPAGE) - stop * (1 - SLIPPAGE)) for n, p in zip(shares, prices))

    average = sum(prices) / len(prices)
    by_risk = math.floor(risk_budget / (average * (1 + SLIPPAGE) - stop * (1 - SLIPPAGE)) + _EPS)
    by_cap = math.floor(cap / average + _EPS)
    total = max(0, min(by_risk, by_cap))
    while total > 0 and (cost_of(_split(total, len(steps))) > cap + _EPS
                         or loss_of(_split(total, len(steps))) > risk_budget + _EPS):
        total -= 1
    limited_by = "risk" if by_risk < by_cap else "max per stock"
    notes = [f"scaled {' · '.join(factor_words)}"] if factor_words else []
    notes.append(f"limited by {limited_by}")
    shares = _split(total, len(steps))
    rows = [s | {"shares": n, "cost": n * s["price"]} for s, n in zip(steps, shares)]
    rows = [{"n": r["n"], "shares": r["shares"], "price": r["price"], "cost": r["cost"], "now": r["now"]} for r in rows]
    base = {"account": float(account), "factor": factor if factor_words else 1.0, "limited_by": limited_by,
            "notes": notes, "steps": rows,
            "math": _math_line(prefs, account, factor, factor_words, average, stop, total, limited_by, cap)}
    if total == 0:
        why = "risk to the stop" if limited_by == "risk" else "max per stock"
        return base | {
            "shares": 0, "cost": 0.0,
            "message": f"Your {why} buys less than one share of this plan.",
            "compact": "Yours: 0 shares",
        }

    cost = cost_of(shares)
    paid = cost * (1 + SLIPPAGE)
    avg = cost / total

    def row(key, label, price, pnl, **more):
        return {"key": key, "label": label, "price": price, "pnl": pnl, "pct_position": pnl / paid,
                "pct_account": pnl / account} | more

    def all_at(price):
        return total * price * (1 - SLIPPAGE) - paid

    levels = [row("stop", f"At the stop {_price(stop)}", stop, all_at(stop), note="the worst case")]
    target = plan.get("target")
    if plan.get("style") == "discount" and _finite(target):
        sold = math.floor(total * DISCOUNT_PART_SOLD + _EPS)
        rest = total - sold
        banked = sold * (target * (1 - SLIPPAGE) - avg * (1 + SLIPPAGE))
        held = rest * (target - avg * (1 + SLIPPAGE))
        levels.append(row(
            "sell_half", f"Sell {sold} at {_price(target)} (sell half)", float(target), banked + held,
            sold=sold, rest=rest, banked=banked, rest_value=rest * target,
            note=f"{_dollars(banked, True)} banked; the other {rest} are worth {_dollars(rest * target)} there",
        ))
        high = (plan.get("inputs") or {}).get("high_52w")
        if _finite(high):
            at_high = banked + rest * (high * (1 - SLIPPAGE) - avg * (1 + SLIPPAGE))
            levels.append(row("old_high", f"The rest sold at the old high {_price(high)}", float(high), at_high,
                              note=f"half sold at {_price(target)}, {rest} at the high"))
    elif _finite(target):
        levels.append(row("target", f"At the target {_price(target)}", float(target), all_at(target)))
    worst = -levels[0]["pnl"]
    reward_risk = levels[1]["pnl"] / worst if len(levels) > 1 and worst > 0 else None

    record = _record(stats, plan.get("style"))
    if record is None:
        expected = {"type": None, "line": NO_HISTORY}
    else:
        dollars = paid * record["avg_return_pct"] / 100
        expected = record | {
            "type": STATS_TYPES[plan["style"]],
            "dollars": dollars,
            "line": (
                f"Past results for this plan type: wins {record['win_rate_pct']:.0f}% of the time, avg win "
                f"{_pct(record['avg_win_pct'])}, avg loss {_pct(record['avg_loss_pct'])} → expected about "
                f"{_dollars(dollars, True)} on this position"
            ),
            "note": (
                f"A historical estimate from {record['trades']} backtested trades of this plan on today's watchlist"
                f"{_span(stats)}: names that fell off the list aren't in it (survivorship bias), so it flatters. "
                "It is not a prediction."
            ),
        }

    return base | {
        "shares": total,
        "cost": cost,
        "average": avg,
        "break_even": avg * (1 + SLIPPAGE) / (1 - SLIPPAGE),
        "buy_line": _buy_line(plan, rows),
        "levels": levels,
        "reward_risk": reward_risk,
        "expected": expected,
        "compact": _compact(plan, rows, -worst, expected),
    }


def _span(stats: Mapping | None) -> str:
    start, end = (stats or {}).get("from"), (stats or {}).get("to")
    return f", {start} to {end}" if isinstance(start, str) and isinstance(end, str) else ""


def _buy_line(plan: Mapping, rows: list[dict]) -> str:
    """ "Buy 15 now (~$4,570) · 15 now (~$4,570) · 16 at $295.99 (~$4,740)", or "Buy 32 at $X (~$Y)"."""
    if plan.get("style") == "discount":
        parts = [f"{r['shares']} {'now' if r['now'] else f'at {_price(r['price'])}'} (~{_dollars(r['cost'])})"
                 for r in rows]
        return f"Buy {' · '.join(parts)}"
    [r] = rows
    words = ORDER_WORDS.get(plan.get("order"), "at")
    return f"Buy {r['shares']} {words} {_price(r['price'])} (~{_dollars(r['cost'])})"


def _compact(plan: Mapping, rows: list[dict], worst: float, expected: dict) -> str:
    """ "Yours: 30 now + 16 at $295.99 · worst −$3,500 · exp +$1,234"."""
    if plan.get("style") == "discount":
        now = sum(r["shares"] for r in rows if r["now"])
        parts = ([f"{now} now"] if now else []) + [f"{r['shares']} at {_price(r['price'])}" for r in rows if not r["now"]]
        buy = " + ".join(parts)
    else:
        [r] = rows
        buy = f"{r['shares']} {ORDER_WORDS.get(plan.get('order'), 'at')} {_price(r['price'])}"
    text = f"Yours: {buy} · worst {_dollars(worst, True)}"
    if expected.get("type"):
        text += f" · exp {_dollars(expected['dollars'], True)}"
    return text


def with_positions(plans: Mapping[str, Mapping | None], meta: Mapping, symbol: str, prefs: Mapping,
                   stats: Mapping | None) -> dict:
    """Copies of a detail's plans (by payload key) with "mine" added where there is something to show."""
    scale, shorts = market_scale(meta, symbol), short_scale(meta, symbol)
    out = {}
    for key, plan in plans.items():
        own = shorts if plan and plan.get("side") == "short" else scale
        mine = position(plan, prefs, scale=own, stats=stats) if plan else None
        out[key] = (dict(plan) | {"mine": mine}) if mine is not None else plan
    return out


# --- shorts -------------------------------------------------------------------------------------------------------


def _short_position(plan: Mapping, prefs: Mapping, *, scale: tuple[float, list[str]], stats: Mapping | None) -> dict | None:
    """"Your position" for a short plan: shares to short, the cash reserve, break-even and the P&L at the stop and
    the target (see the module's notes)."""
    entry, stop = plan.get("entry"), plan.get("stop")
    if plan.get("status") not in SIZED_STATUSES or not (_finite(entry) and _finite(stop) and 0 < entry < stop):
        return None
    account = prefs.get("account_size")
    if not _finite(account) or account <= 0:
        return {"hint": HINT}
    factor, factor_words = scale if prefs.get("scale_for_market", True) else (1.0, [])
    entry, stop = float(entry), float(stop)
    risk_budget = account * prefs["risk_per_trade_pct"] / 100 * factor
    cap = account * prefs["max_per_stock_pct"] / 100 * factor
    per_share = stop * (1 + SLIPPAGE) - entry * (1 - SLIPPAGE)  # sold a little lower, bought back a little higher
    by_risk = math.floor(risk_budget / per_share + _EPS)
    by_cap = math.floor(cap / entry + _EPS)  # the reserve: 100% of the value
    total = max(0, min(by_risk, by_cap))
    limited_by = "risk" if by_risk < by_cap else "max per stock"
    notes = [f"scaled {' · '.join(factor_words)}"] if factor_words else []
    notes.append(f"limited by {limited_by}")
    reserve = total * entry
    steps = [{"n": 1, "shares": total, "price": entry, "cost": reserve, "now": plan.get("order") == "market"}]
    math_line = (
        f"Risk {prefs['risk_per_trade_pct']:g}% of {_whole(account)}"
        + (f" × {factor:.2f} for the market ({' · '.join(factor_words)})" if factor_words else "")
        + f" = {_whole(risk_budget)} ÷ ${per_share:,.2f} lost per share at the stop (short at ${entry:,.2f}, stop "
        f"${stop:,.2f} above) = {by_risk} shares."
        + (f" Max per stock caps the cash reserve (100% of the value) at {_whole(cap)}: {total} shares."
           if limited_by != "risk" else "")
    )
    base = {"account": float(account), "factor": factor if factor_words else 1.0, "limited_by": limited_by,
            "notes": notes, "steps": steps, "math": math_line, "side": "short"}
    if total == 0:
        why = "risk to the stop" if limited_by == "risk" else "max per stock"
        return base | {"shares": 0, "cost": 0.0, "reserve": 0.0,
                       "message": f"Your {why} shorts less than one share of this plan.", "compact": "Yours: 0 shares"}
    proceeds = reserve * (1 - SLIPPAGE)

    def at(price: float) -> float:
        return proceeds - total * price * (1 + SLIPPAGE)

    def row(key, label, price, pnl, **more):
        return {"key": key, "label": label, "price": price, "pnl": pnl, "pct_position": pnl / reserve,
                "pct_account": pnl / account} | more

    levels = [row("stop", f"At the stop {_price(stop)}", stop, at(stop), note="the worst case: the price rose to it")]
    target = plan.get("target")
    if _finite(target):
        levels.append(row("target", f"Covered at the target {_price(float(target))}", float(target), at(float(target)),
                          note="the price fell to it"))
    worst = -levels[0]["pnl"]
    reward_risk = levels[1]["pnl"] / worst if len(levels) > 1 and worst > 0 else None
    record = _record(stats, "short") if plan.get("style") == "trend" else None
    if record is None:
        expected = {"type": None, "line": NO_HISTORY}
    else:
        dollars = reserve * record["avg_return_pct"] / 100
        expected = record | {
            "type": "short", "dollars": dollars,
            "line": (
                f"Past results for this plan type: wins {record['win_rate_pct']:.0f}% of the time, avg win "
                f"{_pct(record['avg_win_pct'])}, avg loss {_pct(record['avg_loss_pct'])} → expected about "
                f"{_dollars(dollars, True)} on this position"
            ),
            "note": (
                f"A historical estimate from {record['trades']} backtested trend shorts on today's watchlist"
                f"{_span(stats)}: today's names are the ones that did well (survivorship bias), which flatters "
                "buys and hurts shorts. It is not a prediction."
            ),
        }
    words = SHORT_WORDS.get(plan.get("order"), "at")
    return base | {
        "shares": total,
        "cost": reserve,
        "reserve": reserve,
        "average": entry,
        "break_even": entry * (1 - SLIPPAGE) / (1 + SLIPPAGE),
        "buy_line": f"Short {total} {words} {_price(entry)} · reserve ~{_dollars(reserve)} (100% of the value, cash)",
        "levels": levels,
        "reward_risk": reward_risk,
        "expected": expected,
        "compact": f"Yours: short {total} {words} {_price(entry)} · worst {_dollars(-worst, True)}"
                   + (f" · exp {_dollars(expected['dollars'], True)}" if expected.get("type") else ""),
    }
