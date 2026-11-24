"""What the Rules account orders (addendum A11, A21), and its trailing stops.

It follows the snapshot's plans mechanically: day orders for the Overview's day picks, trend orders for the top
trend picks and the on-deck triggers, half-size dip (rebound) orders for the dip buys, discount ladders (one order
per tranche still to buy) for the discount picks and the ladders it holds, and once a day after the close it raises
its trend stops and trails the discount tranches that have sold their part. Only plans with status "ok" are traded, and never a stale day or dip plan.

Every buy is sized for the market (tracker.regime): its risk per trade is scaled by the adjusted mood (Risk-on
1.0×, Mixed 0.6×, Risk-off 0.4×) and by the ticker's volatility (High 0.7×, Extreme 0.4×), and on Mixed and
Risk-off days a day or dip plan needs a better reward:risk. Every buy is also sized under the portfolio heat cap
(HEAT_CAP) when it fills, and one that would barely fit under it is skipped before it is placed. A skipped buy is
recorded as rejected, with its reason, so it isn't tried again that session.

It also sells short (place_short_orders, place_day_short_orders): the trend shorts of the short picks and the day
shorts of the day short picks, cash-secured, at half the shared risk (SHORT_RISK_FRACTION) turned round by the mood
(SHORT_REGIME_FACTORS: Risk-off 1.0×, Mixed 0.6×, Risk-on none) and scaled by volatility, under the same heat cap.
Its trend shorts trail down after each close under the 50-day.
"""

import json
import logging
import math
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta
from functools import partial
from sqlite3 import Connection

from tracker import regime
from tracker.accounts import (
    heat_skip,
    is_short,
    live_orders,
    open_positions,
    place_order,
    raise_stop,
    record_rejected,
    session_orders,
    set_note,
    set_order_status,
)
from tracker.config import (
    ACCOUNT_RISK_FRACTION,
    DIP_ENTRY_FACTOR,
    DIP_LOW_DAYS,
    DIP_MA_DAYS,
    DIP_RISK_FRACTION,
    DIP_STOP_ATR,
    DISCOUNT_COOLDOWN_DAYS,
    DISCOUNT_NAME_CAP,
    DISCOUNT_PART_SOLD,
    DISCOUNT_RISK_FRACTION,
    DISCOUNT_STOP,
    DISCOUNT_TAKE_PART_AT,
    DISCOUNT_TRAIL_ATR,
    HEAT_CAP,
    MAX_REPLACEMENTS_PER_TICKER,
    ON_DECK_LOW_DAYS,
    ON_DECK_SHOWN,
    ON_DECK_TRIGGER_FACTOR,
    ORDER_STALE_MINUTES,
    PLAN_BREAKOUT_FACTOR,
    PLAN_DOWN_STOP_ATR,
    PLAN_FALLBACK_TARGET_R,
    PLAN_REACHABLE_ATR,
    PLAN_UP_STOP_CHANGE_FRACTION,
    PLAN_WINDOW_MINUTES,
    SHORT_RISK_FRACTION,
    SHORT_STOP_ATR,
    TREND_BUY_NOW_WITHIN,
    TREND_STOP_BELOW_MA50_ATR,
    TREND_STOP_MIN_ATR,
)
from tracker.dips import DIP_TAG
from tracker.market import BAR, ET, nth_trading_day_after
from tracker.plans import Plan, money
from tracker.scoring import day_gate_checks

log = logging.getLogger(__name__)

ACCOUNT = "rules"
SOURCE = "rules"
TREND_SKIPPED_NOTE = "trend_skipped"  # the only record of trend entries skipped while the market is Risk-off
RISK_OFF = "Risk-off"
RISK_OFF_CANCEL = "cancelled: market is Risk-off"
# The step-2 line of an armed order turned into a market order; the fill's own step 2 names the bar and its close.
ARMED_TO_MARKET = "closed above the trigger at the last close; fill = first regular bar seen"
# An unfilled day or dip buy left this long; its pick may then be ordered again (MAX_REPLACEMENTS_PER_TICKER).
STALE_REASON = f"expired: unfilled for {ORDER_STALE_MINUTES} min"
DAY_CASES = {"up": "Up", "down": "Down", "sideways": "Sideways"}
DIP_PARTS = {"oversold": "oversold", "long_term": "long-term", "news": "news", "bounce": "bounce"}  # by points key
_BAR_MINUTES = BAR // timedelta(minutes=1)
_MINUS = "−"  # the minus sign shown to the user
_EPS = 1e-9  # float tolerance when reward:risk sits exactly on its minimum


# --- Small helpers ----------------------------------------------------------------


def _finite(value) -> float | None:
    """A finite number as a float, else None (None, NaN, infinities, bools and strings are not numbers here)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _positive(value) -> float | None:
    number = _finite(value)
    return number if number is not None and number > 0 else None


def _plan(raw) -> Plan | None:
    """A plan from the snapshot, without the "stale" flag day plans carry beside it; None when there is none."""
    if not isinstance(raw, dict):
        return None
    return Plan(**{key: value for key, value in raw.items() if key != "stale"})


def _row(rows: Iterable[dict] | None, symbol: str) -> dict:
    """A symbol's row in one of the snapshot's lists ("trend" or "day"), or {} when it has none."""
    return next((row for row in rows or () if row.get("symbol") == symbol), {})


def _mood(meta: dict) -> dict:
    return meta.get("mood") or {}


Placer = Callable[[Connection, datetime, dict, str, date], bool]


def _placed(place: Placer, conn: Connection, now: datetime, meta: dict, symbol: str, today: date) -> bool:
    """Whether `place` ordered the symbol's plan. One that raises is logged and counts as not placed, so a
    malformed plan never stops the rest of the cycle, its fill pass and exits included."""
    try:
        return place(conn, now, meta, symbol, today)
    except Exception:
        log.exception("%s: no Rules order placed", symbol)
        return False


def _reward_risk_short(meta: dict, plan: Plan) -> str | None:
    """Why a day or dip plan's reward:risk falls short of what the mood asks (tracker.regime); None when it is
    enough."""
    mood = regime.mood_of(meta)
    needed, reward_risk = regime.min_reward_risk(mood, plan.style), _finite(plan.reward_risk)
    if reward_risk is None or reward_risk >= needed - _EPS:
        return None
    return f"{mood} market: reward:risk {reward_risk:.2f} is below the {needed:g} it needs"


def _skipped(
    conn: Connection, now: datetime, plan: Plan, fraction: float, prices: Mapping[str, float], why_not: str | None
) -> bool:
    """Record the buy (or short) as rejected, and say so, when `why_not` (the mood's reward:risk) or the portfolio
    heat cap rules it out; False when it may be placed. A buy-now market order is judged at its plan's cap."""
    side = getattr(plan, "side", "long")
    if why_not is None:
        price = plan.inputs.get("cap") if plan.order == "market" else plan.entry
        why_not = heat_skip(
            conn, ACCOUNT, prices, price=price, stop=plan.stop, risk_fraction=fraction, cap=HEAT_CAP, side=side
        )
    if why_not is None:
        return False
    entry = {"order": plan.order, "price": plan.entry, "stop": plan.stop, "target": plan.target, "expires": "today"}
    record_rejected(
        conn, ACCOUNT, symbol=plan.symbol, reason=plan.rule, source=SOURCE, why_not=why_not, now=now,
        style=plan.style, entry=entry, side="short" if side == "short" else "buy",
    )
    return True


def _ranges(multiple: float) -> str:
    """A multiple of ATR14 in words."""
    return {0.5: "half a typical day's range", 1.0: "one typical day's range"}.get(
        multiple, f"{multiple:g}× a typical day's range"
    )


def _context_line(meta: dict, symbol: str, in_play_score: float | None = None) -> str:
    """The setup, scores and mood, e.g. "Setup: Uptrend · trend score 81 · in-play score 76 · Market: Risk-on".

    The setup and trend score are left out for a ticker with no trend rank, the in-play score for a trend order.
    """
    parts = []
    trend = _row(meta.get("trend"), symbol)
    if trend.get("status") == "ranked":
        parts.append(f"Setup: {trend.get('setup')}")
        if (total := _finite(trend.get("total"))) is not None:
            parts.append(f"trend score {total:.0f}")
    if in_play_score is not None:
        parts.append(f"in-play score {in_play_score:.0f}")
    parts.append(f"Market: {_mood(meta).get('mood', 'Unknown')}")
    line = " · ".join(parts)
    return line[0].upper() + line[1:]


# --- Day orders -------------------------------------------------------------------


def _window_minutes(plan: Plan) -> int:
    """How much time the plan's window covered: two hours, or less while the session is younger than that."""
    bars = plan.inputs.get("window_bars")
    if isinstance(bars, int) and not isinstance(bars, bool) and bars > 0:
        return min(bars * _BAR_MINUTES, PLAN_WINDOW_MINUTES)
    return PLAN_WINDOW_MINUTES


def _span(minutes: int, *, adjective: bool = False) -> str:
    """A span of minutes as "2 h" or "30 min"; as an adjective, "2-hour" or "30-minute"."""
    if minutes % 60 == 0:
        return f"{minutes // 60}-hour" if adjective else f"{minutes // 60} h"
    return f"{minutes}-minute" if adjective else f"{minutes} min"


def _day_why(meta: dict, plan: Plan, day: dict) -> list[str]:
    """Step 1 of a Rules day order: the plan and its case, the setup and scores, and the actionable checks."""
    vwap, price, atr = plan.inputs["vwap"], _positive(day.get("price")), _positive(day.get("atr"))
    side = {"up": "above", "down": "below"}.get(plan.kind)
    if side is None and price is not None:
        side = "above" if price > vwap else "below" if price < vwap else "at"
    where_price = f"price {side} VWAP {money(vwap)}" if side else f"VWAP {money(vwap)}"
    slope = f"{plan.inputs['slope']:+.1%}".replace("-", _MINUS)
    case = DAY_CASES.get(plan.kind, plan.kind)
    reward_risk = plan.reward_risk
    checks = {
        "In-play gate": day.get("passes_gate") is True,
        "plan valid": plan.stop < plan.entry,
        f"reward:risk {reward_risk:.1f}": reward_risk >= regime.min_reward_risk(regime.mood_of(meta)) - _EPS,
        f"buy level within {PLAN_REACHABLE_ATR:g} × ATR of the price": (
            price is not None and atr is not None and abs(plan.entry - price) <= PLAN_REACHABLE_ATR * atr
        ),
    }
    return [
        f"Day-trade plan, {case} case: last {_span(_window_minutes(plan))} slope {slope}/h, {where_price}",
        _context_line(meta, plan.symbol, _finite(day.get("score"))),
        " · ".join(f"{name} {'✓' if ok else '✗'}" for name, ok in checks.items()),
    ]


def _day_where(plan: Plan) -> str:
    """Where a day order's level came from, for step 2 at the fill."""
    inputs, window = plan.inputs, _span(_window_minutes(plan), adjective=True)
    if plan.kind == "up":
        return f"limit = the higher of VWAP {money(inputs['vwap'])} and the {window} low {money(inputs['window_low'])}"
    if plan.kind == "down":
        return f"trigger = VWAP {money(inputs['vwap'])}"
    return f"trigger = {window} high {money(inputs['window_high'])} × {PLAN_BREAKOUT_FACTOR:g}"


def _known(source: Callable[[], str]) -> str:
    """Where a level came from, worked out from the plan's inputs; "" when the plan lacks one of them."""
    try:
        return source()
    except (KeyError, TypeError, ValueError):
        return ""


def _day_levels(plan: Plan) -> list[str]:
    """Where a day order's stop and target came from, for step 4 at the fill."""
    inputs, window = plan.inputs, _span(_window_minutes(plan), adjective=True)

    def stop() -> str:
        if plan.kind == "up":
            return (
                f"the lower of VWAP {money(inputs['vwap'])} and the {window} low {money(inputs['window_low'])} "
                f"{_MINUS} {PLAN_UP_STOP_CHANGE_FRACTION:g} × the average {_span(_BAR_MINUTES, adjective=True)} "
                f"move {money(inputs['avg_abs_change'])}"
            )
        if plan.kind == "down":
            return f"VWAP {money(inputs['vwap'])} {_MINUS} {PLAN_DOWN_STOP_ATR:g} × ATR {money(inputs['atr'])}"
        return f"the {window} low {money(inputs['window_low'])}"

    def target() -> str:
        named = {"VWAP": inputs.get("vwap"), "the previous close": inputs.get("prev_close"),
                 "the session high": inputs.get("day_high")}
        for name, level in named.items():
            if _finite(level) is not None and math.isclose(level, plan.target):
                return f"{name}, the nearest level above the entry"
        return (
            f"the entry {money(plan.entry)} + {PLAN_FALLBACK_TARGET_R:g} × the risk {money(plan.entry - plan.stop)}"
        )

    return [_known(stop), _known(target)]


def _ordered_this_session(conn: Connection, now: datetime, style: str) -> set[str]:
    """The symbols that may not get another `style` order this session: those with one in any status, unless
    every one of them expired unfilled (STALE_REASON) on an earlier cycle and at most MAX_REPLACEMENTS_PER_TICKER
    of them were themselves re-placements."""
    orders: dict[str, list] = {}
    for order in session_orders(conn, ACCOUNT, now.astimezone(ET).date()):
        if order["style"] == style:
            orders.setdefault(order["symbol"], []).append(order)
    done = set()
    for symbol, placed in orders.items():
        stale = all(o["status"] == "expired" and o["status_reason"] == STALE_REASON for o in placed)
        cycle = now.replace(microsecond=0)  # closed_at is kept to the second: this cycle's expiry isn't "earlier"
        earlier = all(datetime.fromisoformat(o["closed_at"]) < cycle for o in placed if o["closed_at"])
        if not (stale and earlier and len(placed) <= MAX_REPLACEMENTS_PER_TICKER):
            done.add(symbol)
    return done


def place_day_orders(conn: Connection, now: datetime, meta: dict, prices: Mapping[str, float] | None = None) -> None:
    """Order each day pick's plan (A11), once per ticker per session, plus re-placements after expiry.

    A pick the account holds, or already has a day order for this session, is skipped; one whose orders all
    expired unfilled after ORDER_STALE_MINUTES is ordered again on a later cycle, at most
    MAX_REPLACEMENTS_PER_TICKER times. The plan's levels are copied onto the order and never updated, even if the
    ticker later leaves the picks. The risk is scaled for the market; a plan short of the mood's reward:risk, or
    with no room under the heat cap, is recorded as rejected instead (`prices` value the account for the heat).
    """
    today = now.astimezone(ET).date()
    skip = {position["symbol"] for position in open_positions(conn, ACCOUNT)}
    skip |= _ordered_this_session(conn, now, "day")
    place = partial(_day_order, prices=prices)
    for symbol in meta.get("day_picks") or []:
        if symbol not in skip and _placed(place, conn, now, meta, symbol, today):
            skip.add(symbol)


def _day_order(
    conn: Connection, now: datetime, meta: dict, symbol: str, today: date, prices: Mapping[str, float] | None = None
) -> bool:
    """Place the symbol's day plan as an order, or record why it was skipped; False when it has no plan the account
    may trade."""
    raw = (meta.get("day_plans") or {}).get(symbol)
    plan = _plan(raw)
    if plan is None or plan.status != "ok" or raw.get("stale"):
        return False
    scale = regime.risk_scale(meta, symbol, ACCOUNT_RISK_FRACTION)
    if _skipped(conn, now, plan, scale.fraction, prices or {}, _reward_risk_short(meta, plan)):
        return True
    place_order(
        conn,
        ACCOUNT,
        symbol=symbol,
        side="buy",
        style="day",
        type=plan.order,
        price=plan.entry,
        stop=plan.stop,
        target=plan.target,
        expires="today",
        session_date=today,
        reason=plan.rule,
        source=SOURCE,
        why=[*_day_why(meta, plan, _row(meta.get("day"), symbol)), scale.line],
        where=[_day_where(plan)],
        now=now,
        risk_fraction=scale.fraction,
        levels=_day_levels(plan),
        in_play=_in_play(_row(meta.get("day"), symbol)),
        heat_cap=HEAT_CAP,
    )
    return True


def _in_play(day: dict) -> str | None:
    """Which of the in-play gate's tests the day row passes: "move", "volume", "move and volume"; None when it
    passes neither or its move or range is unknown."""
    move, atr_pct = _finite(day.get("move")), _finite(day.get("atr_pct"))
    if move is None or atr_pct is None:
        return None
    moved, heavy = day_gate_checks(move, _finite(day.get("rvol")), atr_pct)
    return " and ".join(name for name, ok in (("move", moved), ("volume", heavy)) if ok) or None


# --- Trend orders -----------------------------------------------------------------


def _trend_where(plan: Plan) -> str:
    """Where a trend order's level came from, for step 2 at the fill."""
    inputs = plan.inputs
    if plan.kind == "buy_now":
        cap_rule = f"{1 + TREND_BUY_NOW_WITHIN:g} × the 50-day {money(inputs['ma50'])}"
        return f"buy now, up to {cap_rule} = {money(inputs['cap'])}"
    if plan.kind == "buy_zone":
        return f"limit = the 50-day {money(inputs['ma50'])}"
    return (
        f"trigger = {ON_DECK_TRIGGER_FACTOR:g} × the 200-day {money(inputs['ma200'])} = {money(plan.entry)}, "
        "judged on the regular-session close"
    )


def _trend_levels(plan: Plan) -> list[str]:
    """Where a trend order's stop came from, for step 4 at the fill; a trend trade has no target."""
    inputs = plan.inputs
    if plan.kind == "on_deck":
        return [_known(lambda: (
            f"the lower of the trigger {money(plan.entry)} {_MINUS} {TREND_STOP_MIN_ATR:g} × ATR "
            f"{money(inputs['atr'])} and the {ON_DECK_LOW_DAYS}-day low {money(inputs['low_20d'])}"
        ))]
    return [_known(lambda: (
        f"the lower of the 50-day {money(inputs['ma50'])} {_MINUS} {TREND_STOP_BELOW_MA50_ATR:g} × ATR "
        f"{money(inputs['atr'])} and the entry {money(plan.entry)} {_MINUS} {TREND_STOP_MIN_ATR:g} × ATR"
    ))]


def place_trend_orders(conn: Connection, now: datetime, meta: dict, prices: Mapping[str, float] | None = None) -> None:
    """The trend orders of the day's first regular cycle (A11).

    While the market is Risk-off nothing is placed, armed close-above orders are cancelled, and the skip is noted
    in TREND_SKIPPED_NOTE (cleared on any other mood). Otherwise armed orders become market orders, filled by this
    cycle's fill pass, and each trend pick and the first ON_DECK_SHOWN on-deck names the account neither holds
    nor has a live order for get their plan's order: buy now at market (up to the plan's cap), a limit at the
    50-day, or a close-above trigger. Every one expires today, so it is placed afresh each morning. On a Mixed day
    the risk is scaled down (tracker.regime); one with no room under the heat cap is recorded as rejected.
    """
    today = now.astimezone(ET).date()
    mood = _mood(meta)
    armed = [order for order in live_orders(conn, ACCOUNT) if order["status"] == "armed"]
    if mood.get("mood") == RISK_OFF:
        for order in armed:
            set_order_status(conn, order["id"], "cancelled", RISK_OFF_CANCEL, now)
        line = mood.get("line") or f"Market: {RISK_OFF}"
        set_note(conn, TREND_SKIPPED_NOTE, f"{today.isoformat()}: no new trend entries, {line}")
        return
    set_note(conn, TREND_SKIPPED_NOTE, "")
    for order in armed:
        set_order_status(conn, order["id"], "open", ARMED_TO_MARKET, now, step=2, type="market")

    skip = {position["symbol"] for position in open_positions(conn, ACCOUNT)}
    skip |= {order["symbol"] for order in live_orders(conn, ACCOUNT)}
    candidates = [*(meta.get("trend_picks") or []), *(meta.get("on_deck") or [])[:ON_DECK_SHOWN]]
    place = partial(_trend_order, prices=prices)
    for symbol in dict.fromkeys(candidates):
        if symbol not in skip and _placed(place, conn, now, meta, symbol, today):
            skip.add(symbol)


def _trend_order(
    conn: Connection, now: datetime, meta: dict, symbol: str, today: date, prices: Mapping[str, float] | None = None
) -> bool:
    """Place the symbol's trend plan as an order, or record why it was skipped; False when it has no plan the
    account may trade."""
    plan = _plan((meta.get("trend_plans") or {}).get(symbol))
    if plan is None or plan.status != "ok":
        return False
    scale = regime.risk_scale(meta, symbol, ACCOUNT_RISK_FRACTION)
    if _skipped(conn, now, plan, scale.fraction, prices or {}, None):
        return True
    buy_now = plan.kind == "buy_now"
    place_order(
        conn,
        ACCOUNT,
        symbol=symbol,
        side="buy",
        style="trend",
        type=plan.order,
        price=None if buy_now else plan.entry,
        stop=plan.stop,
        target=None,
        expires="today",
        session_date=today,
        reason=plan.rule,
        source=SOURCE,
        why=[f"Trend plan, {plan.headline}", _context_line(meta, symbol), scale.line],
        where=[_trend_where(plan)],
        now=now,
        cap=plan.inputs["cap"] if buy_now else None,
        risk_fraction=scale.fraction,
        levels=_trend_levels(plan),
        heat_cap=HEAT_CAP,
    )
    return True


# --- Dip orders -------------------------------------------------------------------


def _points(value) -> str:
    """Dip points as shown: "20", "8.7"."""
    return f"{round(_finite(value) or 0.0, 1):g}"


def _dip_why(meta: dict, symbol: str) -> list[str]:
    """Step 1 of a Rules dip order: the dip score and its parts, the four checks, the mood and the half size."""
    row = _row(meta.get("dip"), symbol)
    points = row.get("points") or {}
    parts = " + ".join(f"{word} {_points(points.get(key))}" for key, word in DIP_PARTS.items())
    score = _finite(row.get("score"))
    checks = " · ".join(f"{check['label']} {'✓' if check['ok'] else '✗'}" for check in row.get("checks") or [])
    return [
        f"Dip-buy rule, {DIP_TAG}: dip score {'unknown' if score is None else f'{score:.0f}'} ({parts})",
        checks[:1] + checks[1:].lower(),  # "Oversold ✓ · long-term intact ✓ · …"
        _context_line(meta, symbol),
        f"Half size: {round(DIP_RISK_FRACTION * 100, 2):g}% risk per trade before the market's scaling; dip buys are "
        "allowed on Risk-off days",
    ]


def place_dip_orders(conn: Connection, now: datetime, meta: dict, prices: Mapping[str, float] | None = None) -> None:
    """Order each dip pick's plan at half size (A21), once per ticker per session, whatever the mood; the half size
    is then scaled for the market like every Rules buy (on a Risk-off day, 7.5% × 0.4 = 3%).

    A pick the account holds, has a live order of any style for, or already had a dip order for this session is
    skipped, unless those dip orders all expired unfilled: then it is ordered again, as day picks are. The order
    is a trigger at the plan's entry, valid for this session only.
    """
    today = now.astimezone(ET).date()
    skip = {position["symbol"] for position in open_positions(conn, ACCOUNT)}
    skip |= {order["symbol"] for order in live_orders(conn, ACCOUNT)}
    skip |= _ordered_this_session(conn, now, "dip")
    place = partial(_dip_order, prices=prices)
    for symbol in meta.get("dip_picks") or []:
        if symbol not in skip and _placed(place, conn, now, meta, symbol, today):
            skip.add(symbol)


def _dip_order(
    conn: Connection, now: datetime, meta: dict, symbol: str, today: date, prices: Mapping[str, float] | None = None
) -> bool:
    """Place the symbol's dip plan as an order, or record why it was skipped; False when it has no plan the account
    may trade."""
    raw = (meta.get("dip_plans") or {}).get(symbol)
    plan = _plan(raw)
    if plan is None or plan.status != "ok" or raw.get("stale"):
        return False
    scale = regime.risk_scale(meta, symbol, DIP_RISK_FRACTION)
    if _skipped(conn, now, plan, scale.fraction, prices or {}, _reward_risk_short(meta, plan)):
        return True
    place_order(
        conn,
        ACCOUNT,
        symbol=symbol,
        side="buy",
        style="dip",
        type="trigger",
        price=plan.entry,
        stop=plan.stop,
        target=plan.target,
        expires="today",
        session_date=today,
        reason=plan.rule,
        source=SOURCE,
        why=[*_dip_why(meta, symbol), scale.line],
        where=[f"trigger = today's high {money(plan.inputs['day_high'])} × {DIP_ENTRY_FACTOR:g}"],
        now=now,
        risk_fraction=scale.fraction,
        heat_cap=HEAT_CAP,
        levels=[
            _known(lambda: (
                f"the {DIP_LOW_DAYS}-day low {money(plan.inputs['low_10d'])} {_MINUS} {DIP_STOP_ATR:g} × ATR "
                f"{money(plan.inputs['atr'])}"
            )),
            f"the {DIP_MA_DAYS}-day average",
        ],
    )
    return True


# --- Discount ladders -------------------------------------------------------------


def _ladder_of(conn: Connection, position) -> dict | None:
    """The ladder record a discount tranche was bought on (its order's), or None when it has none."""
    row = conn.execute("SELECT ladder FROM orders WHERE id = ?", (position["order_id"],)).fetchone()
    if row is None or not row["ladder"]:
        return None
    try:
        ladder = json.loads(row["ladder"])
    except ValueError:
        return None
    return ladder if isinstance(ladder, dict) and isinstance(ladder.get("levels"), list) else None


def _new_ladder(plan: Plan) -> dict | None:
    """A ladder record from a discount plan that is "ok": its levels, the shared stop and target, the 52-week high."""
    if plan.status != "ok" or not plan.ladder:
        return None
    return {
        "levels": [float(t["level"]) for t in plan.ladder], "stop": float(plan.stop), "target": float(plan.target),
        "high": float(plan.inputs["high_52w"]), "average": float(plan.inputs["average"]),
    }


def cooling_off(conn: Connection, account: str, symbol: str, today: date) -> date | None:
    """When a discount ladder that just ended lets the name start a new one: DISCOUNT_COOLDOWN_DAYS trading days
    after its last tranche closed. None when the name is free now."""
    row = conn.execute(
        "SELECT MAX(exit_at) AS last FROM positions WHERE account = ? AND symbol = ? AND style = 'discount' "
        "AND status = 'closed'", (account, symbol),
    ).fetchone()
    if row is None or not row["last"]:
        return None
    free = nth_trading_day_after(datetime.fromisoformat(row["last"]).astimezone(ET).date(), DISCOUNT_COOLDOWN_DAYS)
    return free if today < free else None


def ladder_orders(
    conn: Connection, account: str, symbol: str, plan: Plan | None, price: float | None, today: date
) -> tuple[dict | None, list[dict], str]:
    """The tranches an account should order now for a name's discount ladder: (the ladder record, the tranches to
    order, why none when there are none).

    A name the account already holds in discount tranches keeps the ladder it started on (its levels, stop and
    target never change); the tranches it holds are skipped, and nothing more is bought once a tranche has sold its
    part. A new ladder needs an "ok" discount plan and no ladder ended in the last DISCOUNT_COOLDOWN_DAYS. Each
    tranche is a market buy when its level is at or above the price, else a limit at its level.
    """
    held = [p for p in open_positions(conn, account) if p["symbol"] == symbol]
    if any(p["style"] != "discount" for p in held):
        return None, [], "held in another style"
    if held:
        if any(p["target"] is None for p in held):
            return None, [], "the ladder has taken its part profit"
        ladder = next((found for p in held if (found := _ladder_of(conn, p)) is not None), None)
        if ladder is None:
            return None, [], "no ladder record for the tranches held"
        bought = set()
        for p in held:
            record = _ladder_of(conn, p)
            if record is not None and isinstance(record.get("tranche"), int):
                bought.add(record["tranche"])
    else:
        if (free := cooling_off(conn, account, symbol, today)) is not None:
            return None, [], f"a ladder ended recently; a new one may start on {free.isoformat()}"
        ladder = None if plan is None else _new_ladder(plan)
        if ladder is None:
            return None, [], "no discount plan to start a ladder on"
        bought = set()
    tranches = []
    for n, level in enumerate(ladder["levels"], start=1):
        if n in bought:
            continue
        now = price is not None and level >= price
        tranches.append({"n": n, "level": float(level), "order": "market" if now else "limit"})
    return ladder, tranches, "" if tranches else "every tranche is held"


def _discount_why(meta: dict, symbol: str, plan: Plan | None, ladder: dict, n: int, held: int) -> list[str]:
    levels = " · ".join(money(level) for level in ladder["levels"])
    lines = [
        f"Discount ladder, tranche {n} of {len(ladder['levels'])}: levels {levels} under the 52-week high "
        f"{money(ladder['high'])}" + (f"; {held} already held" if held else ""),
        _context_line(meta, symbol),
    ]
    if plan is not None and plan.inputs.get("quality"):
        lines.append(f"Quality check: {plan.inputs['quality']}")
    return lines


def place_discount_orders(
    conn: Connection, now: datetime, meta: dict, prices: Mapping[str, float] | None = None
) -> None:
    """Order the discount ladders: each discount pick, and every name the account holds in discount tranches.

    Each tranche still to buy gets its own order for this session (expiring at the close, placed again the next
    session): at market when its level is at or above the price, else a limit at its level. Every tranche shares the
    ladder's stop and part-sale target, takes at most a third of DISCOUNT_NAME_CAP of equity, and is sized on a third
    of DISCOUNT_RISK_FRACTION scaled for the market (tracker.regime), under the heat cap. Allowed on Risk-off days:
    buying weakness is the point, at the mood's smaller size. A name with a live order is left alone.
    """
    today = now.astimezone(ET).date()
    prices = prices or {}
    live = {order["symbol"] for order in live_orders(conn, ACCOUNT)}
    held = [p["symbol"] for p in open_positions(conn, ACCOUNT) if p["style"] == "discount"]
    for symbol in dict.fromkeys([*(meta.get("discount_picks") or []), *held]):
        if symbol in live:
            continue
        try:
            _discount_orders(conn, now, meta, symbol, today, prices)
        except Exception:
            log.exception("%s: no Rules discount order placed", symbol)


def _discount_orders(
    conn: Connection, now: datetime, meta: dict, symbol: str, today: date, prices: Mapping[str, float]
) -> None:
    raw = (meta.get("discount_plans") or {}).get(symbol)
    plan = _plan(raw)
    price = _positive(prices.get(symbol)) or (None if plan is None else _positive(plan.inputs.get("price")))
    ladder, tranches, _why_not = ladder_orders(conn, ACCOUNT, symbol, plan, price, today)
    if ladder is None or not tranches:
        return
    count = len(ladder["levels"])
    scale = regime.risk_scale(meta, symbol, DISCOUNT_RISK_FRACTION)
    fraction = round(scale.fraction / count, 6)
    held = count - len(tranches)
    for tranche in tranches:
        market = tranche["order"] == "market"
        level = tranche["level"]
        check = Plan(symbol, "discount", "discount", "ok", order=tranche["order"], entry=level, stop=ladder["stop"],
                     target=ladder["target"], rule=plan.rule if plan else "Discount ladder", inputs={"cap": price})
        if _skipped(conn, now, check, fraction, prices, None):
            continue
        place_order(
            conn,
            ACCOUNT,
            symbol=symbol,
            side="buy",
            style="discount",
            type=tranche["order"],
            price=None if market else level,
            stop=ladder["stop"],
            target=ladder["target"],
            expires="today",
            session_date=today,
            reason=check.rule,
            source=SOURCE,
            why=[*_discount_why(meta, symbol, plan, ladder, tranche["n"], held),
                 f"{scale.line}; a third of it per tranche = {round(fraction * 100, 2):g}%"],
            where=[f"tranche {tranche['n']}: " + (
                f"its level {money(level)} is at or above the price, so buy now" if market
                else f"limit = its level {money(level)}, {1 - level / ladder['high']:.0%} under the 52-week high"
            )],
            now=now,
            risk_fraction=fraction,
            levels=[
                f"the ladder's stop, {DISCOUNT_STOP:.0%} under the planned average {money(ladder['average'])}",
                f"sell {DISCOUNT_PART_SOLD:.0%} at {DISCOUNT_TAKE_PART_AT:.0%} of the way back to the high",
            ],
            heat_cap=HEAT_CAP,
            position_cap=DISCOUNT_NAME_CAP / count,
            ladder=ladder | {"tranche": tranche["n"]},
        )


# --- Shorts -----------------------------------------------------------------------

SHORT_SKIPPED_NOTE = "shorts_skipped"  # the day's reason no shorts were placed (a Risk-on or unknown mood)


def _short_scale(conn: Connection, now: datetime, meta: dict, symbol: str):
    """The short's risk scale (tracker.regime.short_risk_scale) on SHORT_RISK_FRACTION; None, with the day's note
    set, when the mood allows no shorts."""
    scale = regime.short_risk_scale(meta, symbol, SHORT_RISK_FRACTION)
    if scale.fraction <= 0:
        set_note(conn, SHORT_SKIPPED_NOTE, f"{now.astimezone(ET).date().isoformat()}: no shorts, {scale.line}")
        return None
    return scale


def _short_why(meta: dict, plan: Plan, scale, what: str) -> list[str]:
    """Step 1 of a Rules short: the plan, the context, the mood's short factor and the cash-secured terms."""
    return [
        f"{what}, {plan.headline}",
        _context_line(meta, plan.symbol),
        f"Short at half size: {round(SHORT_RISK_FRACTION * 100, 2):g}% risk per short before the market's scaling; "
        "cash-secured (100% of its value held as a reserve), no leverage",
        scale.line,
    ]


def place_short_orders(
    conn: Connection, now: datetime, meta: dict, prices: Mapping[str, float] | None = None
) -> None:
    """The trend shorts of the day's first regular cycle: each short pick (a Downtrend or Breaking-down name whose
    best plan is the short) the account neither holds nor has a live order for gets its plan's sell-short order,
    a limit at the 50-day or a trigger under the 20-day low, valid today. Placed only when the mood allows shorts
    (Mixed or Risk-off); one with no room under the heat cap is recorded as rejected."""
    today = now.astimezone(ET).date()
    skip = {position["symbol"] for position in open_positions(conn, ACCOUNT)}
    skip |= {order["symbol"] for order in live_orders(conn, ACCOUNT)}
    set_note(conn, SHORT_SKIPPED_NOTE, "")
    place = partial(_short_order, prices=prices, source_key="short_plans", style="trend")
    for symbol in meta.get("short_picks") or []:
        if symbol not in skip and _placed(place, conn, now, meta, symbol, today):
            skip.add(symbol)


def place_day_short_orders(
    conn: Connection, now: datetime, meta: dict, prices: Mapping[str, float] | None = None
) -> None:
    """Order each day short pick's plan, once per ticker per session (re-placed after a stale expiry like the day
    buys), when the mood allows shorts. Never a name held or with a live order."""
    today = now.astimezone(ET).date()
    skip = {position["symbol"] for position in open_positions(conn, ACCOUNT)}
    skip |= {order["symbol"] for order in live_orders(conn, ACCOUNT)}
    skip |= _ordered_this_session(conn, now, "day")
    place = partial(_short_order, prices=prices, source_key="day_short_plans", style="day")
    for symbol in meta.get("day_short_picks") or []:
        if symbol not in skip and _placed(place, conn, now, meta, symbol, today):
            skip.add(symbol)


def _short_order(
    conn: Connection, now: datetime, meta: dict, symbol: str, today: date, prices: Mapping[str, float] | None = None,
    source_key: str = "short_plans", style: str = "trend",
) -> bool:
    """Place the symbol's short plan as a sell-short order, or record why it was skipped; False when it has no
    short the account may trade."""
    raw = (meta.get(source_key) or {}).get(symbol)
    plan = _plan(raw)
    if plan is None or plan.status != "ok" or plan.side != "short" or raw.get("stale"):
        return False
    scale = _short_scale(conn, now, meta, symbol)
    if scale is None:
        return False
    if _skipped(conn, now, plan, scale.fraction, prices or {}, None):
        return True
    day = style == "day"
    where = _day_short_where(plan) if day else (
        f"limit = the 50-day {money(plan.inputs['ma50'])}: a rally up to it" if plan.kind == "short_rally"
        else f"trigger = the {ON_DECK_LOW_DAYS}-day low {money(plan.inputs['low_20d'])} × 0.999: a break below it"
    )
    place_order(
        conn,
        ACCOUNT,
        symbol=symbol,
        side="short",
        style=style,
        type=plan.order,
        price=plan.entry,
        stop=plan.stop,
        target=plan.target,
        expires="today",
        session_date=today,
        reason=plan.rule,
        source=SOURCE,
        why=_short_why(meta, plan, scale, "Day short" if day else "Trend short"),
        where=[where],
        now=now,
        risk_fraction=scale.fraction,
        levels=_short_levels(plan),
        in_play=_in_play(_row(meta.get("day"), symbol)) if day else None,
        heat_cap=HEAT_CAP,
    )
    return True


def _day_short_where(plan: Plan) -> str:
    inputs, window = plan.inputs, _span(_window_minutes(plan), adjective=True)
    if plan.kind == "short_vwap":
        return f"limit = the lower of VWAP {money(inputs['vwap'])} and the {window} high {money(inputs['window_high'])}"
    return f"trigger = the {window} low {money(inputs['window_low'])} × {2 - PLAN_BREAKOUT_FACTOR:g}"


def _short_levels(plan: Plan) -> list[str]:
    """Where a short's stop (above) and cover target (below) came from, for step 4 at the fill."""
    inputs = plan.inputs
    if plan.kind == "short_rally":
        stop = _known(lambda: f"the 50-day {money(inputs['ma50'])} + {SHORT_STOP_ATR:g} × ATR {money(inputs['atr'])}")
    elif plan.kind == "short_break" and plan.style == "trend":
        stop = _known(lambda: f"the entry {money(plan.entry)} + one ATR {money(inputs['atr'])}")
    elif plan.kind == "short_vwap":
        stop = _known(lambda: (
            f"the higher of VWAP {money(inputs['vwap'])} and the recent high {money(inputs['window_high'])} + "
            f"{PLAN_UP_STOP_CHANGE_FRACTION:g} × the average move {money(inputs['avg_abs_change'])}"
        ))
    else:
        stop = _known(lambda: f"the recent high {money(inputs['window_high'])}")
    return [stop, "the cover target below the entry, from the plan"]


# --- Trailing stops ---------------------------------------------------------------


def _trail_discount(conn: Connection, now: datetime, meta: dict, session: date, close_on, position) -> None:
    """A discount tranche that has sold its part trails DISCOUNT_TRAIL_ATR typical day's ranges under the close
    (stops only rise, so it trails the highest close since)."""
    close = _positive(close_on(position["symbol"], session))
    atr = _positive(_row(meta.get("trend"), position["symbol"]).get("atr"))
    if close is None or atr is None:
        return
    stop = close - DISCOUNT_TRAIL_ATR * atr
    why = (
        f"{session.isoformat()}: trailed to {money(stop)} = the close {money(close)} {_MINUS} "
        f"{DISCOUNT_TRAIL_ATR:g} × ATR {money(atr)}"
    )
    raise_stop(conn, position["id"], max(position["stop"], stop), why, now)


def _trail_short(conn: Connection, now: datetime, meta: dict, session: date, close_on, position) -> None:
    """A trend short's mirror of the trend trail: after a close under the 50-day, the stop comes down to the higher of
    the 50-day plus SHORT_STOP_ATR typical day's ranges and the close plus one; a short's stop never moves up."""
    row = _row(meta.get("trend"), position["symbol"])
    close = _positive(close_on(position["symbol"], session))
    ma50, atr = _positive(row.get("ma50")), _positive(row.get("atr"))
    if close is None or ma50 is None or atr is None or not close < ma50:
        return
    stop = max(ma50 + SHORT_STOP_ATR * atr, close + TREND_STOP_MIN_ATR * atr)
    why = (
        f"{session.isoformat()}: short stop trailed down to {money(stop)} = the higher of the 50-day {money(ma50)} + "
        f"{_ranges(SHORT_STOP_ATR)} and the close {money(close)} + {_ranges(TREND_STOP_MIN_ATR)} {money(atr)}"
    )
    raise_stop(conn, position["id"], min(position["stop"], stop), why, now)


def trail_stops(
    conn: Connection, now: datetime, meta: dict, session: date, close_on: Callable[[str, date], float | None],
    account: str = ACCOUNT,
) -> None:
    """Raise each Rules trend stop once the session has closed (A11); Claude's positions never trail. A Traders
    persona's trend stops trail by the same rule (`account`).

    A position trails only when its close, 50-day and ATR are all known and the close is above the 50-day; the
    new stop is the lower of the 50-day less half an ATR and the close less one ATR, and a stop never moves down.
    """
    trend = meta.get("trend")
    for position in open_positions(conn, account):
        if position["style"] == "discount" and position["target"] is None:
            _trail_discount(conn, now, meta, session, close_on, position)
            continue
        if position["style"] != "trend":
            continue
        if is_short(position):
            _trail_short(conn, now, meta, session, close_on, position)
            continue
        row = _row(trend, position["symbol"])
        close = _positive(close_on(position["symbol"], session))
        ma50, atr = _positive(row.get("ma50")), _positive(row.get("atr"))
        if close is None or ma50 is None or atr is None or not close > ma50:
            continue
        stop = min(ma50 - TREND_STOP_BELOW_MA50_ATR * atr, close - TREND_STOP_MIN_ATR * atr)
        why = (
            f"{session.isoformat()}: trailed to {money(stop)} = the lower of the 50-day {money(ma50)} {_MINUS} "
            f"{_ranges(TREND_STOP_BELOW_MA50_ATR)} and the close {money(close)} {_MINUS} "
            f"{_ranges(TREND_STOP_MIN_ATR)} {money(atr)}"
        )
        raise_stop(conn, position["id"], max(position["stop"], stop), why, now)
