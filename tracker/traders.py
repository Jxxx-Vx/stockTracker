"""The Traders: 100 rule-based personas (tracker.personas), each trading its own $100,000 account, after the Rules
and Claude accounts on every cycle of the market loop. No Claude anywhere: plain Python on the snapshot's plans.

Each persona is an account named "persona:<id>" in accounts.db and goes through the same engine as the Rules
account (tracker.accounts: sizing, fills, slippage, decision logs) with its own risk, position cap and limit on
open positions. The shared rules hold: long only, cash only, regular-session fills only, never backfilling, and
day positions always sold before the close. A persona starts with $100,000 the first trading-day cycle that sees
it, so one added to personas.toml later starts then.

One cycle, for each persona in its own transaction (one commit each):
- start it if it is new; close a day position whose end-of-day exit was missed; expire earlier orders
- with fresh regular-session bars: turn its armed close-above orders into market orders (or cancel them when it
  sits out a Risk-off day), expire day buys on the last bar, the fill pass, new orders from 7:00 AM to 12:00 PM PT
  (an hour before an early close), the end-of-day exit on the last bar and its time stops
- once after the close: settle today's orders, trail its trend stops the Rules way
- an equity point whenever the fills or the after-the-close step ran
After the close the day's leaderboard ranks are kept (trader_ranks), once per session, for the rank movement.

A persona's order uses the plan's levels with its modifiers on top: the stop's distance × stop_mult, the target
from the plan, none, or a multiple of the risk, its risk fraction, position cap and maximum positions, its
universe, and no new buys on Risk-off days when it sits them out. Each order's decision log names the persona and
the rule that picked the ticker.

A persona with can_short (25 of them, the 8 "short_trend" ones included) also sells short: the trend shorts
(short_picks) and, when it day trades, the day shorts (day_short_picks), cash-secured through the same engine.
Its stop and target modifiers are mirrored (the stop above the entry, an R target below it). Sitting out Risk-off
days stops new buys only: shorts are allowed then. A regime-aware persona scales a short by SHORT_REGIME_FACTORS
(none on Risk-on days) and the volatility factor, under the heat cap. A name is never held on both sides, and
shorts count against the maximum positions. Leveraged and inverse funds are never shorted.

A regime-aware persona (half of them) also sizes like the Rules account (tracker.regime): its risk × the mood's
factor × the ticker's volatility factor, said in its decision log, with every buy under the portfolio heat cap. A
buy that would barely fit under the cap is recorded as rejected, with the reason, instead of placed. The others
trade their risk as written.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from sqlite3 import Connection, Row

from tracker import regime, rules_account
from tracker.accounts import (
    ENTRY_SIDES,
    PERSONA_PREFIX,
    batch,
    equity_of,
    get_note,
    heat_skip,
    live_orders,
    open_positions,
    place_order,
    process_fills,
    record_equity,
    record_rejected,
    session_orders,
    set_note,
    set_order_status,
    start_account,
)
from tracker.config import (
    ACCOUNT_START_CASH,
    DIP_ENTRY_FACTOR,
    DIP_TIME_STOP_DAYS,
    HEAT_CAP,
    MARKET_BENCHMARK,
    RULES_DAY_ORDERS_FROM_ET,
    SHORT_REGIME_FACTORS,
    VOLATILITY_RISK_FACTORS,
)
from tracker.market import ET, is_trading_day, last_regular_bar_start, regular_close
from tracker.personas import LEVERAGED_DAY, STRATEGY_LABELS, TECH, Persona, load_personas, pct_words
from tracker.plans import money
from tracker.simulate import (
    HOLD_DAYS,
    MarketView,
    _close_missed_day_exits,
    _day_exits,
    _day_orders_until,
    _expire_day_buys,
    _expire_earlier_orders,
    _settle_orders,
    _time_stops,
)

log = logging.getLogger(__name__)

CLOSE_DONE_NOTE = "traders_close_done"  # the ET date whose after-the-close step the personas have run
RISK_OFF = "Risk-off"
SIT_OUT_CANCEL = "cancelled: this trader sits out Risk-off days"
ARMED_TO_MARKET = "closed above the trigger at the last close; fill = first regular bar seen"
STYLE_WORDS = {"day": "Day-trade plan", "trend": "Trend plan", "dip": "Dip-buy plan", "discount": "Discount ladder"}



@dataclass(frozen=True)
class Candidate:
    symbol: str
    plan: dict  # the plan as the snapshot stores it
    why: str  # how the rule picked it: "trend pick #2 of the top 3"
    score: float | None = None  # the day row's in-play score, for a day plan's context line


# --- Picking tickers: one function per strategy -------------------------------------------------


def _ok(raw, *, fresh: bool = False) -> bool:
    """A plan that may be traded: status ok, with levels; with `fresh`, not stale either (day and dip plans)."""
    if not isinstance(raw, dict) or raw.get("status") != "ok":
        return False
    if fresh and raw.get("stale"):
        return False
    entry, stop = raw.get("entry"), raw.get("stop")
    if rules_account._positive(entry) is None or rules_account._positive(stop) is None:
        return False
    return stop > entry if raw.get("side") == "short" else stop < entry


def _component(row: dict, key: str) -> float | None:
    for part in (row.get("best") or {}).get("components") or []:
        if part.get("key") == key:
            return rules_account._finite(part.get("score"))
    return None


def _day_score(meta: dict, symbol: str) -> float | None:
    return rules_account._finite(rules_account._row(meta.get("day"), symbol).get("score"))


def _listed(meta: dict, key: str, plans: str, n: int, words: str, *, fresh: bool = False) -> list[Candidate]:
    """The first `n` symbols of a snapshot list whose plan may be traded."""
    picked = []
    for i, symbol in enumerate((meta.get(key) or [])[:n], start=1):
        raw = (meta.get(plans) or {}).get(symbol)
        if _ok(raw, fresh=fresh):
            picked.append(Candidate(symbol, raw, f"{words} #{i} of the top {n}", _day_score(meta, symbol)))
    return picked


def _ranked(meta: dict, n: int, score: Callable[[dict], float | None], words: str) -> list[Candidate]:
    """The top `n` trend rows by `score` (ties keep the snapshot's order), each with its trend plan when ok."""
    scored = [(row["symbol"], value) for row in meta.get("trend") or [] if (value := score(row)) is not None]
    scored.sort(key=lambda item: -item[1])
    picked = []
    for i, (symbol, value) in enumerate(scored[:n], start=1):
        raw = (meta.get("trend_plans") or {}).get(symbol)
        if _ok(raw):
            picked.append(Candidate(symbol, raw, f"{words} {value:.0f}, #{i} of the top {n}"))
    return picked


def _discounts(meta: dict, n: int) -> list[Candidate]:
    """The value strategy: the top `n` names with a discount ladder that is a go, by the Best buys value score
    (a name with no value score ranks after those with one, by its Best buys total)."""
    plans = meta.get("discount_plans") or {}
    rows = [row for row in meta.get("trend") or [] if (plans.get(row["symbol"]) or {}).get("status") == "ok"]
    def key(row):
        value = _component(row, "value")
        total = rules_account._finite((row.get("best") or {}).get("total"))
        return (value is None, -(value or 0.0), -(total or 0.0))
    picked = []
    for i, row in enumerate(sorted(rows, key=key)[:n], start=1):
        value = _component(row, "value")
        score = "no value score" if value is None else f"value score {value:.0f}"
        picked.append(Candidate(row["symbol"], plans[row["symbol"]], f"discount ladder, {score}, #{i} of the top {n}"))
    return picked


def pick(meta: dict, strategy: str, n: int) -> list[Candidate]:
    """What a strategy would buy now from the snapshot, best first, before the persona's universe and limits."""
    if strategy == "trend":
        return _listed(meta, "trend_picks", "trend_plans", n, "trend pick")
    if strategy == "on_deck":
        return [c for c in _listed(meta, "on_deck", "trend_plans", n, "on-deck name") if c.plan.get("kind") == "on_deck"]
    if strategy == "day":
        return _listed(meta, "day_picks", "day_plans", n, "day pick", fresh=True)
    if strategy == "dip":
        return _listed(meta, "dip_picks", "dip_plans", n, "dip buy", fresh=True)
    if strategy == "best_top":
        return _ranked(meta, n, lambda row: rules_account._finite((row.get("best") or {}).get("total")),
                       "Best buys score")
    if strategy == "value":
        return _discounts(meta, n)
    if strategy == "resilience":
        return _ranked(meta, n, lambda row: _component(row, "resilience"), "resilience score")
    if strategy == "short_trend":
        return _listed(meta, "short_picks", "short_plans", n, "trend short")
    if strategy == "day_short":
        return _listed(meta, "day_short_picks", "day_short_plans", n, "day short", fresh=True)
    if strategy == "leveraged_day":
        plans = meta.get("day_plans") or {}
        picked = [s for s in LEVERAGED_DAY if _ok(plans.get(s), fresh=True)][:n]
        return [Candidate(s, plans[s], "leveraged day plan", _day_score(meta, s)) for s in picked]
    raise ValueError(f"unknown strategy {strategy!r}")


def leveraged(meta: dict) -> set[str]:
    """The leveraged funds: the snapshot's trend rows marked leveraged, and the three the strategy names."""
    return {row["symbol"] for row in meta.get("trend") or [] if row.get("status") == "leveraged"} | set(LEVERAGED_DAY)


def in_universe(persona: Persona, symbol: str, levered: set[str]) -> bool:
    if persona.universe == "no_leveraged":
        return symbol not in levered
    if persona.universe == "tech":
        return symbol in TECH
    if persona.universe == "leveraged_only":
        return symbol in levered
    return True


# --- Levels: the plan's, with the persona's modifiers ----------------------------------------------


@dataclass(frozen=True)
class Levels:
    entry: float  # the plan's entry: the reference the stop distance and an R target are measured from
    stop: float
    target: float | None
    stop_line: str
    target_line: str


def levels(persona: Persona, plan: dict) -> Levels | None:
    """The persona's stop and target on a plan; None when the stop would not be a price below the entry (above it
    for a short, whose R target sits below the entry)."""
    if plan.get("side") == "short":
        return _short_levels(persona, plan)
    entry, plan_stop = float(plan["entry"]), float(plan["stop"])
    distance = entry - plan_stop
    stop = round(entry - persona.stop_mult * distance, 2)
    if not 0 < stop < entry:
        return None
    if persona.stop_mult == 1:
        stop_line = f"the plan's stop {money(plan_stop)}"
    else:
        stop_line = (
            f"the entry {money(entry)} − {persona.stop_mult:g} × the plan's stop distance {money(distance)} "
            f"(plan stop {money(plan_stop)})"
        )
    plan_target = rules_account._positive(plan.get("target"))
    if persona.target == "plan":
        target = plan_target
        target_line = "the plan's target" if target is not None else ""
    elif persona.target == "none":
        target, target_line = None, ""
    else:
        target = round(entry + persona.target * (entry - stop), 2)
        target_line = f"the entry + {persona.target:g}R = {money(entry)} + {persona.target:g} × {money(entry - stop)}"
    return Levels(entry, stop, target, stop_line, target_line)


def _short_levels(persona: Persona, plan: dict) -> Levels | None:
    """The mirror for a short: the stop stop_mult × the plan's distance above the entry, an R target below it."""
    entry, plan_stop = float(plan["entry"]), float(plan["stop"])
    distance = plan_stop - entry
    stop = round(entry + persona.stop_mult * distance, 2)
    if not stop > entry > 0:
        return None
    if persona.stop_mult == 1:
        stop_line = f"the plan's stop {money(plan_stop)}"
    else:
        stop_line = (
            f"the entry {money(entry)} + {persona.stop_mult:g} × the plan's stop distance {money(distance)} "
            f"(plan stop {money(plan_stop)})"
        )
    plan_target = rules_account._positive(plan.get("target"))
    if persona.target == "plan":
        target = plan_target
        target_line = "the plan's cover target" if target is not None else ""
    elif persona.target == "none":
        target, target_line = None, ""
    else:
        target = round(entry - persona.target * (stop - entry), 2)
        if target <= 0:
            return None
        target_line = f"the entry − {persona.target:g}R = {money(entry)} − {persona.target:g} × {money(stop - entry)}"
    return Levels(entry, stop, target, stop_line, target_line)


def _short_scale(meta: dict, symbol: str, base: float) -> tuple[float, str]:
    """A regime-aware persona's short risk: `base` × the mood's short factor × the volatility factor, with its line."""
    from tracker.regime import mood_of, volatility_words

    mood = mood_of(meta)
    by_mood = SHORT_REGIME_FACTORS.get(mood, 0.0)
    vol = (meta.get("volatility") or {}).get(symbol)
    vol = vol if isinstance(vol, dict) and vol.get("label") in VOLATILITY_RISK_FACTORS else None
    by_vol = VOLATILITY_RISK_FACTORS[vol["label"]] if vol else 1.0
    fraction = round(base * by_mood * by_vol, 6)
    line = (f"{mood} market: short risk {by_mood:.1f}× · {volatility_words(vol)}: risk {by_vol:.1f}× → "
            f"{pct_words(fraction)} risk per trade")
    return fraction, line


def _modifiers_line(p: Persona, lv: Levels, plan: dict) -> str:
    if p.target == "plan":
        target = "the plan's target" if lv.target is not None else "no target (the plan has none)"
    elif p.target == "none":
        target = "no target"
    else:
        target = f"target {p.target:g}R"
    return (
        f"{p.name}'s modifiers: risk {pct_words(p.risk_fraction)} · stop {p.stop_mult:g}× the plan's distance "
        f"({money(plan['stop'])} → {money(lv.stop)}) · {target} · at most {pct_words(p.max_position_pct)} of "
        f"equity in one position · at most {p.max_positions} positions"
    )


# --- One persona's cycle -------------------------------------------------------------------------


@dataclass
class Cycle:
    """What every persona sees this cycle, worked out once."""

    now: datetime
    meta: dict
    market: MarketView
    today: date
    fills: bool  # fresh regular-session bars: fills, orders and exits may run
    window: bool  # new orders may be placed
    last_bar: bool  # the session's last regular bar
    settle: bool  # the once-a-day after-the-close step is due
    risk_off: bool
    levered: set[str]
    mood: str  # the adjusted mood (Risk-on, Mixed, Risk-off or Unknown), for the short factors
    picks: dict  # (strategy, n) → candidates

    def candidates(self, strategy: str, n: int) -> list[Candidate]:
        key = (strategy, n)
        if key not in self.picks:
            self.picks[key] = pick(self.meta, strategy, n)
        return self.picks[key]


def _hold_days(persona: Persona) -> Callable[[Row], int | None]:
    """The persona's time stop: its max_hold_days, else the dip plan's 10 days on a dip position; never on a day
    position, which the end-of-day exit sells."""
    def days(position: Row) -> int | None:
        if position["style"] == "day":
            return None
        if persona.max_hold_days is not None:
            return persona.max_hold_days
        return HOLD_DAYS.get(position["style"])

    return days


def _armed(conn: Connection, p: Persona, c: Cycle) -> None:
    """Armed close-above orders for today become market orders, or are cancelled while it sits out Risk-off."""
    for order in live_orders(conn, p.account):
        if order["status"] != "armed" or order["session_date"] != c.today.isoformat():
            continue
        if p.sit_out_risk_off and c.risk_off:
            set_order_status(conn, order["id"], "cancelled", SIT_OUT_CANCEL, c.now)
        else:
            set_order_status(conn, order["id"], "open", ARMED_TO_MARKET, c.now, step=2, type="market")


def _where(plan: dict) -> str:
    """Where the order's level came from, as the Rules account says it (step 2 at the fill)."""
    obj = rules_account._plan(plan)
    try:
        if obj.style == "day":
            return rules_account._day_where(obj)
        if obj.style == "trend":
            return rules_account._trend_where(obj)
        return f"trigger = today's high {money(obj.inputs['day_high'])} × {DIP_ENTRY_FACTOR:g}"
    except (KeyError, TypeError, ValueError):
        return f"{obj.order} order at the plan's entry {money(obj.entry)}"


def place_orders(conn: Connection, p: Persona, c: Cycle) -> int:
    """New buy (and, for a can_short persona, sell-short) orders by the persona's rules; returns how many it placed.

    Each ticker is ordered at most once per session, never while held (either side) or with a live order, never
    outside its universe, and never beyond its maximum positions (held plus live entries, shorts included). No new
    buys on a Risk-off day when it sits those out; its shorts still go on.
    """
    longs = not (p.sit_out_risk_off and c.risk_off)
    shorts = p.can_short and (not p.regime_aware or SHORT_REGIME_FACTORS.get(c.mood, 0.0) > 0)
    lists = [s for s in p.strategies if (s == "short_trend" and shorts) or (s != "short_trend" and longs)]
    if shorts and p.can_short and "short_trend" not in p.strategies:
        lists.append("short_trend")
    if shorts and "day" in p.strategies:
        lists.append("day_short")
    if not lists:
        return 0
    held = open_positions(conn, p.account)
    live = live_orders(conn, p.account)
    taken = {row["symbol"] for row in held} | {row["symbol"] for row in live}
    taken |= {row["symbol"] for row in session_orders(conn, p.account, c.today) if row["side"] in ENTRY_SIDES}
    # a name counts once, however many discount tranches of it are held or ordered
    slots = p.max_positions - len(
        {row["symbol"] for row in held} | {row["symbol"] for row in live if row["side"] in ENTRY_SIDES}
    )
    placed = 0
    ladders = {row["symbol"] for row in held if row["style"] == "discount"}
    for strategy in lists:
        candidates = c.candidates(strategy, p.top_n)
        if strategy in ("short_trend", "day_short"):
            candidates = [cand for cand in candidates if cand.symbol not in c.levered]  # never short a levered fund
        if strategy == "value":  # a ladder it holds keeps buying its tranches after the name leaves the top
            listed = {cand.symbol for cand in candidates}
            plans = c.meta.get("discount_plans") or {}
            candidates = candidates + [Candidate(s, plans.get(s) or {"style": "discount"}, "a ladder it holds")
                                       for s in sorted(ladders - listed)]
        for candidate in candidates:
            if candidate.plan.get("style") == "discount":
                if candidate.symbol in ladders:
                    if candidate.symbol not in {row["symbol"] for row in live}:
                        placed += _ladder(conn, p, c, strategy, candidate)
                    continue
            if slots <= 0:
                return placed
            if candidate.symbol in taken or not in_universe(p, candidate.symbol, c.levered):
                continue
            if candidate.plan.get("style") == "discount":
                if (n := _ladder(conn, p, c, strategy, candidate)):
                    taken.add(candidate.symbol)
                    slots -= 1
                    placed += n
                continue
            try:
                ok = _order(conn, p, c, strategy, candidate)
            except Exception:
                log.exception("%s: no order for %s", p.account, candidate.symbol)
                ok = False
            if ok:
                taken.add(candidate.symbol)
                slots -= 1
                placed += 1
    return placed


def _order(conn: Connection, p: Persona, c: Cycle, strategy: str, candidate: Candidate) -> bool:
    """Place the persona's buy on the candidate's plan; False when it has no usable levels, or (regime-aware) the
    heat cap leaves too little room, which is recorded as a rejected order so it isn't tried again this session."""
    plan = candidate.plan
    lv = levels(p, plan)
    if lv is None:
        return False
    style, order = plan["style"], plan.get("order")
    short = plan.get("side") == "short"
    if style == "dip":
        order = "trigger"
    market = order == "market"
    cap = rules_account._positive((plan.get("inputs") or {}).get("cap")) if market and not short else None
    reason = f"{p.name} · {STRATEGY_LABELS[strategy]}: {plan.get('rule', '')}"
    why = [  # step 1
        f"{p.name} ({p.id}), {STRATEGY_LABELS[strategy]} rule: {candidate.why}",
        f"{STYLE_WORDS.get(style, 'Plan')}, {plan.get('headline', '')}",
        rules_account._context_line(c.meta, candidate.symbol, candidate.score if style == "day" else None),
        _modifiers_line(p, lv, plan),
    ]
    if short:
        why.insert(1, "Sell short, cash-secured: 100% of the short's value is held as a reserve; the stop sits "
                      "above the entry and the cover target below")
    fraction, heat_cap = p.risk_fraction, None
    if p.regime_aware:
        if short:
            fraction, line = _short_scale(c.meta, candidate.symbol, p.risk_fraction)
            if fraction <= 0:
                return False
        else:
            scale = regime.risk_scale(c.meta, candidate.symbol, p.risk_fraction)
            fraction, line = scale.fraction, scale.line
        heat_cap = HEAT_CAP
        why.append(f"Regime-aware: {line}")
        price = (cap or c.market.prices.get(candidate.symbol)) if market else lv.entry
        why_not = heat_skip(conn, p.account, c.market.prices, price=price, stop=lv.stop, risk_fraction=fraction,
                            side="short" if short else "long")
        if why_not is not None:
            entry = {"order": order, "price": lv.entry, "stop": lv.stop, "target": lv.target, "expires": "today"}
            record_rejected(conn, p.account, symbol=candidate.symbol, reason=reason, source=p.account,
                            why_not=why_not, now=c.now, style=style, entry=entry, side="short" if short else "buy")
            return False
    place_order(
        conn,
        p.account,
        symbol=candidate.symbol,
        side="short" if short else "buy",
        style=style,
        type=order,
        price=None if market else lv.entry,
        stop=lv.stop,
        target=lv.target,
        expires="today",
        session_date=c.today,
        reason=reason,
        source=p.account,
        why=why,
        where=[_where(plan)],
        now=c.now,
        cap=cap if market and style == "trend" and not short else None,
        risk_fraction=fraction,
        levels=[lv.stop_line, lv.target_line],
        heat_cap=heat_cap,
    )
    return True


def _ladder(conn: Connection, p: Persona, c: Cycle, strategy: str, candidate: Candidate) -> int:
    """The persona's orders for a discount ladder: one per tranche still to buy (rules_account.ladder_orders).
    A new ladder's stop is the persona's stop_mult × the plan's distance under the planned average; its part-sale
    target is always the plan's (the ladder needs it). Each tranche risks a third of the persona's risk, takes at
    most a third of its position cap, and is regime-scaled when the persona is. Returns how many it placed."""
    plan = rules_account._plan(candidate.plan) if candidate.plan.get("status") else None
    price = rules_account._positive(c.market.prices.get(candidate.symbol))
    ladder, tranches, _ = rules_account.ladder_orders(conn, p.account, candidate.symbol, plan, price, c.today)
    if ladder is None or not tranches:
        return 0
    held = any(row["symbol"] == candidate.symbol for row in open_positions(conn, p.account))
    if not held and p.stop_mult != 1:
        stop = round(ladder["average"] - p.stop_mult * (ladder["average"] - ladder["stop"]), 2)
        if not 0 < stop < min(t["level"] for t in tranches):
            return 0
        ladder = ladder | {"stop": stop}
    count = len(ladder["levels"])
    fraction, heat_cap = p.risk_fraction, None
    why_tail = []
    if p.regime_aware:
        scale = regime.risk_scale(c.meta, candidate.symbol, p.risk_fraction)
        fraction, heat_cap = scale.fraction, HEAT_CAP
        why_tail.append(f"Regime-aware: {scale.line}")
    fraction = round(fraction / count, 6)
    reason = f"{p.name} · {STRATEGY_LABELS[strategy]}: {candidate.plan.get('rule', 'its discount ladder')}"
    placed = 0
    for tranche in tranches:
        market = tranche["order"] == "market"
        level = tranche["level"]
        if heat_cap is not None:
            why_not = heat_skip(conn, p.account, c.market.prices, price=price if market else level,
                                stop=ladder["stop"], risk_fraction=fraction)
            if why_not is not None:
                entry = {"order": tranche["order"], "price": level, "stop": ladder["stop"],
                         "target": ladder["target"], "expires": "today"}
                record_rejected(conn, p.account, symbol=candidate.symbol, reason=reason, source=p.account,
                                why_not=why_not, now=c.now, style="discount", entry=entry)
                continue
        place_order(
            conn, p.account, symbol=candidate.symbol, side="buy", style="discount", type=tranche["order"],
            price=None if market else level, stop=ladder["stop"], target=ladder["target"], expires="today",
            session_date=c.today, reason=reason, source=p.account,
            why=[
                f"{p.name} ({p.id}), {STRATEGY_LABELS[strategy]} rule: {candidate.why}",
                f"Discount ladder, tranche {tranche['n']} of {count} at {money(level)}",
                rules_account._context_line(c.meta, candidate.symbol),
                f"{p.name}'s modifiers: a third of its {pct_words(p.risk_fraction)} risk and of its "
                f"{pct_words(p.max_position_pct)} position cap per tranche · stop {p.stop_mult:g}× the plan's "
                f"distance ({money(ladder['stop'])}) · the plan's part-sale target",
                *why_tail,
            ],
            where=[f"tranche {tranche['n']}: " + ("at or above the price, so buy now" if market
                                                   else f"limit = its level {money(level)}")],
            now=c.now, risk_fraction=fraction, levels=["the ladder's stop", "the ladder's part-sale target"],
            heat_cap=heat_cap, position_cap=p.max_position_pct / count, ladder=ladder | {"tranche": tranche["n"]},
        )
        placed += 1
    return placed


def _start(conn: Connection, p: Persona, c: Cycle) -> bool:
    """Start the persona's account on a trading day (or update its limits); False while it hasn't started."""
    exists = conn.execute("SELECT 1 FROM accounts WHERE name = ?", (p.account,)).fetchone() is not None
    if not exists and not is_trading_day(c.today):
        return False
    start_account(
        conn, p.account, c.now, c.market.prices.get(MARKET_BENCHMARK),
        position_cap=p.max_position_pct, max_positions=p.max_positions,
    )
    return True


def persona_cycle(conn: Connection, p: Persona, c: Cycle) -> None:
    """One persona's turn, in the order the module docstring gives."""
    if not _start(conn, p, c):
        return
    account, clock = p.account, c.now.astimezone(ET).time()
    _close_missed_day_exits(conn, c.now, c.market, account)
    _expire_earlier_orders(conn, c.now, c.today, account)
    if c.fills:
        _armed(conn, p, c)
        if c.last_bar:
            _expire_day_buys(conn, c.now, account)
        process_fills(conn, c.now, c.market.bars, c.market.prices, account)
        if c.window:
            place_orders(conn, p, c)
        if c.last_bar:
            _day_exits(conn, c.now, c.market.bars, account)
        _time_stops(conn, c.now, c.market.bars, c.today, clock, account, _hold_days(p))
    if c.settle:
        _settle_orders(conn, c.now, c.today, c.market, account)
        rules_account.trail_stops(conn, c.now, c.meta, c.today, c.market.close_on, account=account)
    if c.fills or c.settle:
        record_equity(conn, c.now, c.market.prices, (account,))


def make_cycle(conn: Connection, now: datetime, meta: dict, market: MarketView) -> Cycle:
    et = now.astimezone(ET)
    today, clock = et.date(), et.time()
    trading = is_trading_day(today)
    return Cycle(
        now=now,
        meta=meta,
        market=market,
        today=today,
        fills=bool(market.bars),
        window=trading and RULES_DAY_ORDERS_FROM_ET <= clock < _day_orders_until(today),
        last_bar=trading and clock >= last_regular_bar_start(today),
        settle=trading and clock >= regular_close(today) and get_note(conn, CLOSE_DONE_NOTE) != today.isoformat(),
        risk_off=(meta.get("mood") or {}).get("mood") == RISK_OFF,
        levered=leveraged(meta),
        mood=regime.mood_of(meta),
        picks={},
    )


def run(
    conn: Connection, now: datetime, meta: dict, market: MarketView, personas: list[Persona] | None = None
) -> None:
    """Every persona's cycle, each in its own transaction; one that raises is rolled back and logged, and the
    rest carry on. After the close, the day's ranks are kept once."""
    if personas is None:
        personas, errors = load_personas()
        for error in errors:
            log.debug("personas.toml: %s", error)
    if not personas:
        return
    c = make_cycle(conn, now, meta, market)
    for persona in personas:
        try:
            with batch(conn):
                persona_cycle(conn, persona, c)
        except Exception:
            log.exception("%s: this cycle was rolled back", persona.account)
    if c.settle:
        with batch(conn):
            record_ranks(conn, c.today, market.prices)
            set_note(conn, CLOSE_DONE_NOTE, c.today.isoformat())


def record_ranks(conn: Connection, session: date, prices: dict) -> None:
    """Every started persona's rank by return since its start, at this session's close (once per session)."""
    names = [row["name"] for row in conn.execute("SELECT name FROM accounts WHERE name LIKE ?", (f"{PERSONA_PREFIX}%",))]
    returns = sorted(((equity_of(conn, name, prices) / ACCOUNT_START_CASH - 1, name) for name in names),
                     key=lambda item: (-item[0], item[1]))
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO trader_ranks (session, account, rank, total_return) VALUES (?, ?, ?, ?)",
            [(session.isoformat(), name, rank, ret) for rank, (ret, name) in enumerate(returns, start=1)],
        )
