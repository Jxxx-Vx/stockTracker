"""Write personas.toml: the 100 Traders personas, the same every run (a fixed seed).

    python scripts/make_personas.py            # writes personas.toml at the project root
    python scripts/make_personas.py out.toml   # or somewhere else

Every strategy is covered, the whole risk range is used, a few personas are deliberately extreme (an all-in
gambler, ultra-cautious ones), and no two share a name or a set of rules. Exactly half are regime-aware, spread
evenly across the strategies (assign_regime_aware), chosen after everything else so the rest of each persona is
the same as before the trait existed. Each bio says the persona's real rules in plain English. Hand edits to
personas.toml are fine; running this again replaces them.
"""

import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tracker.personas import STRATEGIES, TECH, parse_persona, pct_words  # noqa: E402

SEED = 20261120
COUNT = 100
REGIME_AWARE = 50  # how many personas size for the market and under the heat cap
SHORT_TREND = 8   # personas turned into dedicated trend shorters (strategy "short_trend")
CAN_SHORT = 25    # personas that may sell short, the short_trend ones included
# How many personas trade each strategy alone; the rest mix two or three.
ALONE = {"trend": 13, "best_top": 11, "dip": 11, "day": 11, "on_deck": 9, "value": 10, "resilience": 9,
         "leveraged_day": 8}
RISKS = (0.005, 0.0075, 0.01, 0.0125, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.06, 0.075, 0.09, 0.1, 0.12, 0.15)
POSITION_PCTS = (0.1, 0.15, 0.2, 0.25, 0.33, 0.4, 0.5, 0.6, 0.75, 1.0)
TARGETS = ("plan", "none", 1.0, 1.5, 2.0, 3.0)
HOLDS = ("none", 5, 10, 20)

# Hand-made extremes first: they keep their names, and the generated ones fill in around them.
EXTREMES = [
    dict(id="all-in-alice", name="All-in Alice", strategy="best_top", risk_fraction=0.15, max_position_pct=1.0,
         max_positions=1, stop_mult=1.5, target="none", max_hold_days="none", sit_out_risk_off=False,
         universe="all", top_n=1,
         bio="The gambler: puts the whole account into the single best Best buys name, risks 15% on a loose stop, "
             "no target, no time limit, never sits out."),
    dict(id="nervous-nate", name="Nervous Nate", strategy="trend", risk_fraction=0.01, max_position_pct=0.25,
         max_positions=3, stop_mult=0.5, target="plan", max_hold_days=10, sit_out_risk_off=True,
         universe="no_leveraged", top_n=3,
         bio="Buys only uptrends, risks 1%, tight stops, sells after 10 days, sits out Risk-off days."),
    dict(id="ultra-cautious-ursula", name="Ultra-cautious Ursula", strategy="trend", risk_fraction=0.005,
         max_position_pct=0.1, max_positions=10, stop_mult=0.5, target=1.5, max_hold_days=5,
         sit_out_risk_off=True, universe="no_leveraged", top_n=5,
         bio="Ten tiny trend positions: risks 0.5%, at most 10% in any one, tight stops, takes 1.5R, out within "
             "5 days, sits out Risk-off days."),
    dict(id="timid-tilly", name="Timid Tilly", strategy="value", risk_fraction=0.005, max_position_pct=0.15,
         max_positions=4, stop_mult=0.5, target=1.0, max_hold_days=5, sit_out_risk_off=True,
         universe="no_leveraged", top_n=4,
         bio="Buys the cheapest names on a go plan, risks 0.5%, tight stops, takes 1R and runs, sits out "
             "Risk-off days."),
    dict(id="leverage-larry", name="Leverage Larry", strategy="leveraged_day", risk_fraction=0.15,
         max_position_pct=1.0, max_positions=1, stop_mult=1.5, target=3.0, max_hold_days="none",
         sit_out_risk_off=False, universe="leveraged_only", top_n=3,
         bio="All-in day trades in SQQQ, AGQ and UGL only: 15% risk, loose stop, aims for 3R, sold by the close."),
    dict(id="yolo-yvonne", name="Yolo Yvonne", strategy="mixed", mix=["day", "leveraged_day"], risk_fraction=0.15,
         max_position_pct=1.0, max_positions=2, stop_mult=0.5, target="plan", max_hold_days="none",
         sit_out_risk_off=False, universe="all", top_n=3,
         bio="Day trades only, regular and leveraged: 15% risk on tight stops, the plan's targets, never sits out."),
    dict(id="steady-stan", name="Steady Stan", strategy="mixed", mix=["trend", "best_top", "dip"],
         risk_fraction=0.02, max_position_pct=0.33, max_positions=6, stop_mult=1.0, target="plan",
         max_hold_days=20, sit_out_risk_off=True, universe="all", top_n=3,
         bio="A bit of everything long-term: trend picks, Best buys and dip buys at 2% risk, the plans' stops, "
             "out within 20 days, sits out Risk-off days."),
]

ADJECTIVES = {
    "cautious": ["Careful", "Prudent", "Wary", "Gentle", "Quiet", "Modest", "Patient", "Humble", "Mild", "Sensible",
                 "Calm", "Polite", "Shy", "Tidy", "Fussy", "Hesitant"],
    "moderate": ["Methodical", "Balanced", "Sober", "Practical", "Diligent", "Measured", "Studious", "Earnest",
                 "Focused", "Honest", "Solid", "Keen", "Sharp", "Clever", "Savvy", "Brisk", "Jolly", "Curious",
                 "Restless", "Chatty", "Dapper", "Groovy", "Lucky", "Nimble", "Orderly", "Upbeat", "Vigilant",
                 "Witty", "Zen"],
    "aggressive": ["Bold", "Daring", "Brash", "Fearless", "Hungry", "Fierce", "Gutsy", "Plucky", "Spirited",
                   "Zippy", "Rowdy", "Hasty", "Feisty", "Jumpy", "Pushy", "Loud"],
    "reckless": ["Reckless", "Wild", "Crazy", "Mad", "Frantic", "Manic", "Rogue", "Daredevil", "Kamikaze",
                 "Gonzo", "Turbo", "Hotshot"],
}
STRATEGY_ADJECTIVES = {
    "trend": ["Trendy", "Surfing", "Momentum", "Riding"],
    "best_top": ["Picky", "Choosy", "Classy", "Top-shelf"],
    "dip": ["Bargain", "Contrarian", "Bottom-fishing", "Bouncy"],
    "day": ["Twitchy", "Speedy", "Quick", "Scalping"],
    "on_deck": ["Watchful", "Waiting", "Breakout", "Lurking"],
    "value": ["Thrifty", "Frugal", "Penny-wise", "Coupon"],
    "resilience": ["Sturdy", "Stubborn", "Tough", "Rock-steady"],
    "leveraged_day": ["Rocket", "Triple", "Juiced", "Nitro"],
    "short_trend": ["Bearish", "Grim", "Gloomy", "Sour"],
}
FIRST_NAMES = {
    "A": ["Amy", "Arlo", "Ava", "Abe"], "B": ["Barb", "Bob", "Bea", "Benny", "Bruno"], "C": ["Carl", "Cora", "Cliff",
    "Cass", "Chad", "Cleo"], "D": ["Dora", "Dave", "Dina", "Dex", "Dot"], "E": ["Ed", "Elsa", "Ezra", "Edie"],
    "F": ["Fran", "Fred", "Fay", "Finn"], "G": ["Gus", "Gina", "Greta", "Gabe"], "H": ["Hank", "Hazel", "Hugo",
    "Hattie"], "I": ["Ivy", "Ike"], "J": ["Jack", "Jill", "June", "Jeb", "Jojo"], "K": ["Kate", "Kurt", "Kiki",
    "Kip"], "L": ["Lou", "Lola", "Lenny", "Liz"], "M": ["Max", "Mabel", "Milo", "Moe", "Mia"], "N": ["Ned", "Nina",
    "Nora"], "O": ["Otto", "Olive", "Ozzie"], "P": ["Pam", "Pete", "Polly", "Percy", "Pip"], "Q": ["Quinn"],
    "R": ["Rita", "Ray", "Rex", "Rosa", "Rudy", "Roxy"], "S": ["Sam", "Sally", "Sid", "Suki", "Stu", "Sadie"],
    "T": ["Ted", "Tina", "Toby", "Tess", "Trix"], "U": ["Uma", "Ulf"], "V": ["Vic", "Vera", "Vince"],
    "W": ["Walt", "Wendy", "Wes", "Winnie"], "Z": ["Zoe", "Zack", "Zelda"],
}
STRATEGY_PHRASES = {
    "trend": "the top {n} trend picks", "best_top": "the top {n} Best buys", "dip": "the top {n} dip buys",
    "day": "the top {n} day picks", "on_deck": "the first {n} on-deck breakouts", "value": "the {n} cheapest names",
    "resilience": "the {n} most resilient names", "leveraged_day": "leveraged day plans",
    "short_trend": "the top {n} trend shorts",
}
UNIVERSE_PHRASES = {"all": "", "no_leveraged": " (no leveraged funds)", "tech": " in tech only",
                    "leveraged_only": " (leveraged funds only)"}


def temperament(risk: float) -> str:
    if risk < 0.01:
        return "cautious"
    if risk < 0.05:
        return "moderate"
    return "aggressive" if risk <= 0.10 else "reckless"


def bio(p: dict) -> str:
    """The persona's real rules in one plain-English line."""
    mix = p.get("mix") or [p["strategy"]]
    what = " + ".join(STRATEGY_PHRASES[s].format(n=p["top_n"]) for s in mix)
    verb = "Shorts" if mix == ["short_trend"] else "Buys"
    parts = [f"{verb} {what}{UNIVERSE_PHRASES[p['universe']]}", f"risks {pct_words(p['risk_fraction'])}"]
    parts.append({0.5: "tight stops", 1.0: "the plan's stops", 1.5: "loose stops"}[p["stop_mult"]])
    target = p["target"]
    parts.append("the plan's targets" if target == "plan" else "no targets" if target == "none" else f"takes {target:g}R")
    parts.append(f"max {p['max_positions']} at {pct_words(p['max_position_pct'])} each")
    if p["max_hold_days"] != "none":
        parts.append(f"sells after {p['max_hold_days']} days")
    parts.append("sits out Risk-off days" if p["sit_out_risk_off"] else "trades every day")
    if p.get("regime_aware"):
        parts.append("regime-aware")
    if p.get("can_short") and mix != ["short_trend"]:
        parts.append("also shorts")
    return ", ".join(parts) + "."


def _universe(rng: random.Random, strategies: list[str]) -> str:
    if strategies == ["leveraged_day"]:
        return rng.choice(["leveraged_only", "all"])
    if "leveraged_day" in strategies:
        return "all"
    if any(s in ("dip",) for s in strategies):
        return rng.choice(["all", "no_leveraged"])
    return rng.choice(["all", "all", "no_leveraged", "tech"])


def generate() -> list[dict]:
    rng = random.Random(SEED)
    personas = [dict(p) for p in EXTREMES]
    strategies = [s for s in STRATEGIES if s != "short_trend"]  # the long strategies the draw picks from
    used_names = {p["name"] for p in personas}
    used_rules = {_rules(parse_persona(p)) for p in personas}
    plan = [s for s, n in ALONE.items() for _ in range(n)]
    plan += ["mixed"] * (COUNT - len(personas) - len(plan))
    rng.shuffle(plan)
    risks = list(RISKS) * (len(plan) // len(RISKS) + 1)
    rng.shuffle(risks)
    for i, strategy in enumerate(plan):
        while True:
            if strategy == "mixed":
                pool = [s for s in strategies if s != "leveraged_day"] + ["leveraged_day"]
                mix = rng.sample(pool, rng.choice([2, 2, 3]))
            else:
                mix = [strategy]
            p = dict(
                strategy=strategy, risk_fraction=risks[i], max_position_pct=rng.choice(POSITION_PCTS),
                max_positions=rng.randint(1, 10), stop_mult=rng.choice((0.5, 1.0, 1.5)), target=rng.choice(TARGETS),
                max_hold_days=rng.choice(HOLDS), sit_out_risk_off=rng.random() < 0.5, universe=_universe(rng, mix),
                top_n=rng.randint(1, 3) if mix == ["day"] else rng.randint(1, 8),
            )
            if strategy == "mixed":
                p["mix"] = mix
            key = _rules(parse_persona(_with_identity(p, "x", "X x")))
            if key not in used_rules:
                break
            risks[i] = rng.choice(RISKS)
        used_rules.add(key)
        name = _name(rng, p, mix, used_names)
        used_names.add(name)
        personas.append(_with_identity(p, name.lower().replace(" ", "-"), name))
    assign_regime_aware(personas)
    assign_shorts(personas)
    return personas


def assign_shorts(personas: list[dict]) -> None:
    """Turn SHORT_TREND generated single-strategy personas into dedicated trend shorters, then mark CAN_SHORT of
    them in all (those included) able to sell short. A separate seeded draw after everything else, so every other
    field stays as it was. A leveraged-only persona never shorts (leveraged funds aren't shorted), nor do the
    hand-made extremes. Only the strategy and the bio change for the shorters; only the bio for the others."""
    rng = random.Random(SEED + 1)
    hand_made = {p["id"] for p in EXTREMES}
    able = [p for p in personas if p["id"] not in hand_made and p["universe"] != "leveraged_only"]
    # in pairs, one regime-aware and one not, from one strategy each: every strategy stays half regime-aware
    groups = sorted({p["strategy"] for p in able} - {"mixed", "leveraged_day"})
    shorters = []
    for strategy in rng.sample(groups, SHORT_TREND // 2):
        members = [p for p in able if p["strategy"] == strategy]
        shorters += [rng.choice([p for p in members if p["regime_aware"] is aware]) for aware in (True, False)]
    for p in shorters:
        p["strategy"] = "short_trend"
        p["can_short"] = True
    rest = [p for p in able if p not in shorters]
    for p in rng.sample(rest, CAN_SHORT - SHORT_TREND):
        p["can_short"] = True
    for p in personas:
        if p.get("can_short"):
            p["bio"] = bio(p)


def assign_regime_aware(personas: list[dict], count: int = REGIME_AWARE) -> None:
    """Mark `count` of the personas regime-aware (half of them), spread evenly across the strategies: within each
    strategy ("mixed" is one), every other persona in order of risk, so each takes half its members and both
    groups span the risk range. A strategy with an odd number of members gets the odd one in turn, starting with
    the first such strategy, so the total comes out exact. No random draw: the rest of the generator is untouched.
    """
    groups: dict[str, list[dict]] = {}
    for p in personas:
        groups.setdefault(p["strategy"], []).append(p)
    odd_gets_extra = True
    for strategy in sorted(groups, key=lambda s: ((*STRATEGIES, "mixed").index(s))):
        members = sorted(groups[strategy], key=lambda p: (p["risk_fraction"], p["id"]))
        first = 0
        if len(members) % 2:
            first = 0 if odd_gets_extra else 1
            odd_gets_extra = not odd_gets_extra
        aware = {id(p) for p in members[first::2]}
        for p in members:
            p["regime_aware"] = id(p) in aware
    assert sum(p["regime_aware"] for p in personas) == count, "the strategies' sizes must allow an exact split"
    hand_made = {p["id"]: p["bio"] for p in EXTREMES}
    for p in personas:
        if p["id"] in hand_made:
            p["bio"] = hand_made[p["id"]] + (" Regime-aware." if p["regime_aware"] else "")
        else:
            p["bio"] = bio(p)


def _rules(persona) -> tuple:
    return persona.rules_key()


def _with_identity(p: dict, ident: str, name: str) -> dict:
    out = {"id": ident, "name": name, "bio": "x"} | p
    out["bio"] = bio(out)
    return out


def _name(rng: random.Random, p: dict, mix: list[str], used: set[str]) -> str:
    """An alliterative name: an adjective from the strategy or the temperament, and a first name with its letter."""
    adjectives = STRATEGY_ADJECTIVES[mix[0]] + ADJECTIVES[temperament(p["risk_fraction"])]
    rng.shuffle(adjectives)
    for adjective in adjectives:
        for first in rng.sample(FIRST_NAMES.get(adjective[0].upper(), []), len(FIRST_NAMES.get(adjective[0].upper(), []))):
            name = f"{adjective} {first}"
            if name not in used:
                return name
    for adjective in sorted(a for group in ADJECTIVES.values() for a in group):
        for first in FIRST_NAMES.get(adjective[0], []):
            if f"{adjective} {first}" not in used:
                return f"{adjective} {first}"
    raise RuntimeError("ran out of names")


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, float):
        return repr(value)
    return str(value)


ORDER = ("id", "name", "bio", "strategy", "mix", "risk_fraction", "max_position_pct", "max_positions", "stop_mult",
         "target", "max_hold_days", "sit_out_risk_off", "regime_aware", "universe", "top_n", "can_short")


def to_toml(personas: list[dict]) -> str:
    lines = [
        "# The Traders: 100 rule-based personas, each trading its own simulated $100,000 account. No Claude.",
        "# Written by scripts/make_personas.py (run it again to start over); hand edits are fine.",
        "# Fields and their ranges are described at the top of tracker/personas.py. A bad entry is skipped and",
        f"# shown on the Traders tab. The tech universe is: {', '.join(TECH)}.",
        "",
    ]
    for p in personas:
        lines.append("[[persona]]")
        for key in [*ORDER, *(k for k in p if k not in ORDER)]:
            if key in p:
                lines.append(f"{key} = {_toml_value(p[key])}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    out = Path(argv[0]) if argv else ROOT / "personas.toml"
    personas = generate()
    out.write_text(to_toml(personas), encoding="utf-8", newline="\n")
    print(f"Wrote {len(personas)} personas to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
