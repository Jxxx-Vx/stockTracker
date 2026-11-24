"""The Traders personas (personas.toml): 100 rule-based traders, each trading its own simulated $100,000 account.

No persona uses Claude: each is a handful of parameters on top of the snapshot's plans, and tracker.traders turns
them into orders. This module reads and checks the file and says each persona's rules in plain English.

    [[persona]]
    id = "nervous-nate"                 # a-z, 0-9 and dashes; its account is "persona:nervous-nate"
    name = "Nervous Nate"
    bio = "Buys only uptrends, risks 1%, tight stops, sits out Risk-off days."
    strategy = "trend"                  # or "mixed", with  mix = ["trend", "dip"]
    risk_fraction = 0.01                # 0.005 to 0.15 of equity at risk per trade
    max_position_pct = 0.25             # 0.1 to 1.0 of equity in one position
    max_positions = 3                   # 1 to 10
    stop_mult = 0.5                     # 0.5, 1.0 or 1.5 × the plan's stop distance
    target = "plan"                     # "plan", "none" or a multiple of the risk (R), e.g. 2.0
    max_hold_days = 10                  # "none", 5, 10 or 20 trading days
    sit_out_risk_off = true
    regime_aware = true                 # optional, false when left out: see below
    universe = "all"                    # "all", "no_leveraged", "tech" or "leveraged_only"
    top_n = 3                           # 1 to 10: how far down a ranked list it buys
    can_short = true                    # optional, false when left out: also sells short (see below)

A regime-aware persona sizes like the Rules account (tracker.regime): its risk per trade × the mood's factor
(Risk-on 1.0×, Mixed 0.6×, Risk-off 0.4×) × the ticker's volatility factor (High 0.7×, Extreme 0.4×), under the
portfolio heat cap (HEAT_CAP). The others trade their risk as written, whatever the market.

Shorts (cash-secured, no leverage, tracker.accounts): a persona with can_short also sells short the snapshot's
trend shorts (short_picks), and the day shorts (day_short_picks) when it day trades; the "short_trend" strategy
shorts the trend shorts only (it always can_short). Its stop and target modifiers are mirrored: the stop sits
above the entry and an R target below it. Sitting out Risk-off days means no new buys; shorts are still allowed
then. A regime-aware persona sizes its shorts by the short factors (SHORT_REGIME_FACTORS: none on Risk-on days).
Leveraged and inverse funds are never shorted.

A bad entry is skipped with a reason, and the rest still load; the page shows the reasons.
"""

import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from tracker.config import HEAT_CAP, REGIME_RISK_FACTORS, VOLATILITY_RISK_FACTORS, paths

FILE = "personas.toml"
STRATEGIES = ("trend", "best_top", "dip", "day", "on_deck", "value", "resilience", "leveraged_day", "short_trend")
MIXED = "mixed"
STRATEGY_LABELS = {
    "trend": "Trend",
    "best_top": "Best buys",
    "dip": "Dip",
    "day": "Day",
    "on_deck": "On deck",
    "value": "Value",
    "resilience": "Resilience",
    "leveraged_day": "Leveraged day",
    "short_trend": "Short trend",
    "day_short": "Day short",  # not a strategy: the day shorts a can_short day trader adds
    MIXED: "Mixed",
}
UNIVERSES = ("all", "no_leveraged", "tech", "leveraged_only")
# "tech": an explicit list, so the universe never changes behind the persona's back when the watchlist does.
TECH = ("AAPL", "ALAB", "ASML", "AVGO", "GOOGL", "INTC", "META", "MU", "NVDA", "ORCL", "PLTR", "TSM")
LEVERAGED_DAY = ("SQQQ", "AGQ", "UGL")  # the leveraged_day strategy's only tickers
STOP_MULTS = (0.5, 1.0, 1.5)
HOLD_DAYS = (None, 5, 10, 20)
RISK_RANGE = (0.005, 0.15)
POSITION_PCT_RANGE = (0.1, 1.0)
MAX_POSITIONS_RANGE = (1, 10)
TOP_N_RANGE = (1, 10)
TARGET_R_RANGE = (0.5, 10.0)
ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
NAME_MAX = 40
BIO_MAX = 240
FIELDS = (
    "id", "name", "bio", "strategy", "mix", "risk_fraction", "max_position_pct", "max_positions", "stop_mult",
    "target", "max_hold_days", "sit_out_risk_off", "universe", "top_n", "regime_aware", "can_short",
)


@dataclass(frozen=True)
class Persona:
    id: str
    name: str
    bio: str
    strategy: str  # one of STRATEGIES, or MIXED
    strategies: tuple[str, ...]  # what it trades, in order: the strategy alone, or the mix
    risk_fraction: float
    max_position_pct: float
    max_positions: int
    stop_mult: float
    target: str | float  # "plan", "none" or a multiple of R
    max_hold_days: int | None
    sit_out_risk_off: bool
    universe: str
    top_n: int
    regime_aware: bool = False  # sizes for the market and under the heat cap (tracker.regime)
    can_short: bool = False  # also sells short the trend shorts (and the day shorts when it day trades)

    @property
    def account(self) -> str:
        return f"persona:{self.id}"

    @property
    def label(self) -> str:
        """The strategy as the leaderboard shows it: "Trend", "Mixed: Trend + Dip"."""
        if self.strategy != MIXED:
            return STRATEGY_LABELS[self.strategy]
        return f"Mixed: {' + '.join(STRATEGY_LABELS[s] for s in self.strategies)}"

    def rules_key(self) -> tuple:
        """Everything that decides how it trades; no two personas may share one."""
        return (
            self.strategies, self.risk_fraction, self.max_position_pct, self.max_positions, self.stop_mult,
            self.target, self.max_hold_days, self.sit_out_risk_off, self.universe, self.top_n, self.regime_aware,
            self.can_short,
        )


class PersonaError(ValueError):
    """One persona entry that can't be used."""


# --- Checking one entry ----------------------------------------------------------------


def _number(raw: dict, key: str, low: float, high: float) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise PersonaError(f"{key} must be a number from {low:g} to {high:g}")
    if not low <= value <= high:
        raise PersonaError(f"{key} must be from {low:g} to {high:g}, got {value:g}")
    return float(value)


def _whole(raw: dict, key: str, low: int, high: int) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PersonaError(f"{key} must be a whole number from {low} to {high}")
    return value


def _text(raw: dict, key: str, most: int) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PersonaError(f"{key} is required")
    value = " ".join(value.split())
    if len(value) > most:
        raise PersonaError(f"{key} is longer than {most} characters")
    return value


def _strategies(raw: dict) -> tuple[str, tuple[str, ...]]:
    strategy = raw.get("strategy")
    if strategy in STRATEGIES:
        if "mix" in raw:
            raise PersonaError("mix is only for strategy = \"mixed\"")
        return strategy, (strategy,)
    if strategy != MIXED:
        raise PersonaError(f"strategy must be one of {', '.join((*STRATEGIES, MIXED))}")
    mix = raw.get("mix")
    if not isinstance(mix, list) or len(mix) < 2 or not all(item in STRATEGIES for item in mix):
        raise PersonaError(f"a mixed strategy needs mix = a list of two or more of {', '.join(STRATEGIES)}")
    if len(set(mix)) != len(mix):
        raise PersonaError("mix names a strategy twice")
    return MIXED, tuple(mix)


def _target(raw: dict) -> str | float:
    value = raw.get("target")
    if value in ("plan", "none"):
        return value
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise PersonaError('target must be "plan", "none" or a multiple of the risk, such as 2.0')
    low, high = TARGET_R_RANGE
    if not low <= value <= high:
        raise PersonaError(f"target must be from {low:g}R to {high:g}R, got {value:g}")
    return float(value)


def _hold(raw: dict) -> int | None:
    value = raw.get("max_hold_days", "none")
    if value == "none":
        return None
    if isinstance(value, bool) or value not in HOLD_DAYS:
        raise PersonaError('max_hold_days must be "none", 5, 10 or 20')
    return int(value)


def parse_persona(raw) -> Persona:
    """One [[persona]] table as a Persona; PersonaError saying what is wrong otherwise."""
    if not isinstance(raw, dict):
        raise PersonaError("each persona must be a [[persona]] table")
    unknown = sorted(set(raw) - set(FIELDS))
    if unknown:
        raise PersonaError(f"unknown field {unknown[0]!r}")
    ident = raw.get("id")
    if not isinstance(ident, str) or ID_PATTERN.fullmatch(ident) is None:
        raise PersonaError("id must be 1 to 40 of a-z, 0-9 and dashes, starting with a letter or digit")
    strategy, strategies = _strategies(raw)
    stop_mult = raw.get("stop_mult")
    if isinstance(stop_mult, bool) or stop_mult not in STOP_MULTS:
        raise PersonaError("stop_mult must be 0.5, 1.0 or 1.5")
    sit_out = raw.get("sit_out_risk_off")
    if not isinstance(sit_out, bool):
        raise PersonaError("sit_out_risk_off must be true or false")
    regime_aware = raw.get("regime_aware", False)
    if not isinstance(regime_aware, bool):
        raise PersonaError("regime_aware must be true or false")
    universe = raw.get("universe")
    if universe not in UNIVERSES:
        raise PersonaError(f"universe must be one of {', '.join(UNIVERSES)}")
    if "leveraged_day" in strategies and universe in ("no_leveraged", "tech"):
        raise PersonaError(f"leveraged_day can't trade anything in the {universe} universe")
    can_short = raw.get("can_short", False)
    if not isinstance(can_short, bool):
        raise PersonaError("can_short must be true or false")
    if "short_trend" in strategies:
        if universe == "leveraged_only":
            raise PersonaError("short_trend can't trade leveraged funds: they are never shorted")
        can_short = True
    return Persona(
        id=ident,
        name=_text(raw, "name", NAME_MAX),
        bio=_text(raw, "bio", BIO_MAX),
        strategy=strategy,
        strategies=strategies,
        risk_fraction=_number(raw, "risk_fraction", *RISK_RANGE),
        max_position_pct=_number(raw, "max_position_pct", *POSITION_PCT_RANGE),
        max_positions=_whole(raw, "max_positions", *MAX_POSITIONS_RANGE),
        stop_mult=float(stop_mult),
        target=_target(raw),
        max_hold_days=_hold(raw),
        sit_out_risk_off=sit_out,
        universe=universe,
        top_n=_whole(raw, "top_n", *TOP_N_RANGE),
        regime_aware=regime_aware,
        can_short=can_short,
    )


# --- The file -----------------------------------------------------------------------------


def personas_path() -> Path:
    return paths().home / FILE


def load_personas(path: Path | None = None) -> tuple[list[Persona], list[str]]:
    """The usable personas in file order, and a line for each entry skipped (or for a file that can't be read).

    No file is no personas and no errors. A repeated id, name or set of rules skips the later entry.
    """
    path = path or personas_path()
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        return [], []
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [], [f"{FILE} can't be read: {exc}"]
    entries = raw.get("persona", [])
    if not isinstance(entries, list):
        return [], [f"{FILE}: each persona must be a [[persona]] table (double brackets)"]
    personas, errors = [], []
    ids, names, rules = set(), set(), {}
    for index, entry in enumerate(entries, start=1):
        label = entry.get("id") if isinstance(entry, dict) and isinstance(entry.get("id"), str) else f"#{index}"
        try:
            persona = parse_persona(entry)
            if persona.id in ids:
                raise PersonaError("the id is used by an earlier persona")
            if persona.name.casefold() in names:
                raise PersonaError("the name is used by an earlier persona")
            if persona.rules_key() in rules:
                raise PersonaError(f"its rules are the same as {rules[persona.rules_key()]}'s")
        except PersonaError as exc:
            errors.append(f"persona {label[:40]}: {exc}; skipped")
            continue
        ids.add(persona.id)
        names.add(persona.name.casefold())
        rules[persona.rules_key()] = persona.id
        personas.append(persona)
    return personas, errors


# --- The rules in plain English ------------------------------------------------------------------

_STRATEGY_WORDS = {
    "trend": "the top {n} trend picks (uptrends above the 200-day), on the trend plan",
    "best_top": "the top {n} Best buys by the combined score, on the trend plan",
    "dip": "the top {n} dip buys (sharp drops or oversold names starting to bounce), on the rebound plan",
    "day": "the top {n} day-trade picks, on the day plan",
    "on_deck": "the first {n} on-deck names, on a close above 1.01 × the 200-day",
    "value": "the {n} cheapest names by the Best buys value score that have a discount ladder, in three tranches",
    "resilience": "the {n} most resilient names by the Best buys resilience score, when their trend plan is a go",
    "leveraged_day": "day plans for SQQQ, AGQ and UGL only",
    "short_trend": "the top {n} trend shorts (Downtrend or Breaking-down names), sold short on the trend short plan",
}
_UNIVERSE_WORDS = {
    "all": "Any ticker on the watchlist.",
    "no_leveraged": "Never a leveraged fund.",
    "tech": f"Tech names only: {', '.join(TECH)}.",
    "leveraged_only": f"Leveraged funds only ({', '.join(LEVERAGED_DAY)}).",
}


def pct_words(fraction: float) -> str:
    """0.01 → "1%", 0.005 → "0.5%", 0.125 → "12.5%"."""
    return f"{round(fraction * 100, 2):g}%"


def rules_text(p: Persona) -> list[str]:
    """The persona's rules as plain-English sentences, made from its parameters alone."""
    buys = [_STRATEGY_WORDS[s].format(n=p.top_n) for s in p.strategies]
    lines = [f"Buys {buys[0]}." if len(buys) == 1 else f"Buys from {len(buys)} lists: " + "; ".join(buys) + "."]
    lines.append(_UNIVERSE_WORDS[p.universe])
    lines.append(
        f"Risks {pct_words(p.risk_fraction)} of the account per trade, puts at most "
        f"{pct_words(p.max_position_pct)} in one position, and holds at most {p.max_positions} "
        f"position{'s' if p.max_positions != 1 else ''} at once."
    )
    stop = {0.5: "half the plan's distance (a tight stop)", 1.0: "the plan's stop",
            1.5: "1.5 × the plan's distance (a loose stop)"}[p.stop_mult]
    if p.target == "plan":
        target = "takes profit at the plan's target (trend plans have none: it rides the trailing stop)"
    elif p.target == "none":
        target = "never sets a profit target: it rides the stop"
    else:
        target = f"takes profit at {p.target:g}R ({p.target:g} × what it risked)"
    lines.append(f"Stop: {stop}; it {target}.")
    if p.max_hold_days is None:
        hold = "No time limit on a trade" + (" (dip buys keep the plan's 10-day time stop)." if "dip" in p.strategies
                                             else ".")
    else:
        hold = f"Sells anything still open after {p.max_hold_days} trading days."
    if any(s in ("day", "leveraged_day") for s in p.strategies):
        hold += " Day trades are always sold before the close."
    lines.append(hold)
    lines.append("Sits out Risk-off days: no new buys." if p.sit_out_risk_off else "Keeps buying on Risk-off days.")
    if p.can_short:
        terms = (
            "cash-secured (100% of each short's value held as a reserve, a borrow fee): the stop above the entry, "
            "the target below. Shorts are allowed on Risk-off days; leveraged and inverse funds are never shorted."
        )
        if p.strategies == ("short_trend",):
            lines.append(f"Its shorts are {terms}")
        else:
            day = " and the day shorts" if "day" in p.strategies else ""
            lines.append(f"Sells short the top {p.top_n} trend shorts{day} too, {terms}")
    if p.regime_aware:
        mood, vol = REGIME_RISK_FACTORS, VOLATILITY_RISK_FACTORS
        lines.append(
            f"Regime-aware: scales its risk with the market (Mixed {mood['Mixed']:g}×, Risk-off {mood['Risk-off']:g}×) "
            f"and the ticker's volatility (High {vol['High']:g}×, Extreme {vol['Extreme']:g}×), and keeps its total "
            f"open risk under {HEAT_CAP:.0%} of the account."
        )
    else:
        lines.append("Not regime-aware: risks the same whatever the market.")
    return lines
