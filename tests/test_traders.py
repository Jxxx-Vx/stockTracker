"""The Traders personas: loading and checking personas.toml, the generator, each strategy's picks, each modifier,
sizing, exits, the cycle (fast, isolated from the two accounts) and the ranks kept at the close."""

import json
import time as clock
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

import pytest

from tests.test_simulate import (
    DIP_PLAN,
    DIP_ROW,
    TREND_PLANS,
    _lines,
    day_plan,
    flat,
    meta,
    pt,
    trend_meta,
    view,
)
from tracker import traders
from tracker.accounts import connect, live_orders, open_positions, place_order, process_fills
from tracker.config import ROOT
from tracker.plans import discount_plan
from tracker.personas import (
    STRATEGIES,
    Persona,
    PersonaError,
    load_personas,
    parse_persona,
    rules_text,
)
from tracker.simulate import run as simulate_run

SCRIPTS = ROOT / "scripts"
BASE = dict(
    id="test-tom", name="Test Tom", bio="Tests things.", strategy="day", risk_fraction=0.01, max_position_pct=1.0,
    max_positions=3, stop_mult=1.0, target="plan", max_hold_days="none", sit_out_risk_off=False, universe="all",
    top_n=3,
)


def persona(**over) -> Persona:
    return parse_persona(BASE | over)


@pytest.fixture
def conn(tmp_path, home):
    connection = connect(tmp_path / "accounts.db")
    yield connection
    connection.close()


def write_personas(path: Path, entries: list[dict]) -> Path:
    gen = _generator()
    path.write_text(gen.to_toml(entries), encoding="utf-8")
    return path


def _generator():
    import importlib.util

    spec = importlib.util.spec_from_file_location("make_personas", SCRIPTS / "make_personas.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def account_orders(conn, account):
    return conn.execute("SELECT * FROM orders WHERE account = ? ORDER BY id", (account,)).fetchall()


# --- Loading and checking ---------------------------------------------------------------------


def test_a_valid_file_loads_in_order(tmp_path):
    path = write_personas(tmp_path / "p.toml", [BASE, BASE | {"id": "b", "name": "Bea", "risk_fraction": 0.02}])
    personas, errors = load_personas(path)
    assert errors == [] and [p.id for p in personas] == ["test-tom", "b"]
    assert personas[0].account == "persona:test-tom" and personas[0].max_hold_days is None
    assert personas[0].label == "Day"


def test_no_file_is_no_personas_and_no_errors(tmp_path):
    assert load_personas(tmp_path / "missing.toml") == ([], [])


def test_an_unreadable_file_is_one_error(tmp_path):
    path = tmp_path / "p.toml"
    path.write_text("[[persona]\nid=", encoding="utf-8")
    personas, [error] = load_personas(path)
    assert personas == [] and "can't be read" in error


@pytest.mark.parametrize("change, words", [
    ({"risk_fraction": 0.2}, "risk_fraction must be from 0.005 to 0.15"),
    ({"risk_fraction": 0.001}, "risk_fraction must be from"),
    ({"risk_fraction": "1%"}, "risk_fraction must be a number"),
    ({"max_position_pct": 0.05}, "max_position_pct"),
    ({"max_positions": 11}, "max_positions"),
    ({"max_positions": True}, "max_positions"),
    ({"stop_mult": 2.0}, "stop_mult"),
    ({"target": "moon"}, "target"),
    ({"target": 20.0}, "target must be from"),
    ({"max_hold_days": 7}, "max_hold_days"),
    ({"sit_out_risk_off": "yes"}, "sit_out_risk_off"),
    ({"universe": "crypto"}, "universe"),
    ({"top_n": 0}, "top_n"),
    ({"strategy": "astrology"}, "strategy must be one of"),
    ({"strategy": "mixed"}, "mix"),
    ({"strategy": "mixed", "mix": ["trend"]}, "mix"),
    ({"strategy": "mixed", "mix": ["trend", "trend"]}, "twice"),
    ({"strategy": "leveraged_day", "universe": "tech"}, "leveraged_day"),
    ({"id": "Bad Id"}, "id must be"),
    ({"name": ""}, "name is required"),
    ({"bio": "x" * 300}, "bio is longer"),
    ({"colour": "red"}, "unknown field"),
])
def test_a_bad_entry_is_skipped_with_its_reason_and_the_rest_load(tmp_path, change, words):
    good = BASE | {"id": "good", "name": "Good Gus", "risk_fraction": 0.03}
    path = write_personas(tmp_path / "p.toml", [BASE | change, good])
    personas, [error] = load_personas(path)
    assert [p.id for p in personas] == ["good"]
    assert words in error and error.endswith("; skipped")


def test_repeated_ids_names_or_rules_skip_the_later_entry(tmp_path):
    entries = [
        BASE,
        BASE | {"name": "Other", "risk_fraction": 0.02},  # same id
        BASE | {"id": "other", "name": "TEST TOM", "risk_fraction": 0.03},  # same name, any case
        BASE | {"id": "twin", "name": "Twin", "bio": "Same rules, other words."},  # same rules
    ]
    personas, errors = load_personas(write_personas(tmp_path / "p.toml", entries))
    assert [p.id for p in personas] == ["test-tom"]
    assert ["id is used" in errors[0], "name is used" in errors[1], "same as test-tom" in errors[2]] == [True] * 3


def test_rules_in_plain_english_come_from_the_parameters():
    p = persona(strategy="mixed", mix=["trend", "dip"], risk_fraction=0.005, max_position_pct=0.25,
                max_positions=1, stop_mult=0.5, target=2.0, max_hold_days=5, sit_out_risk_off=True,
                universe="no_leveraged", top_n=4)
    text = " ".join(rules_text(p))
    for words in ("top 4 trend picks", "top 4 dip buys", "Never a leveraged fund", "Risks 0.5%", "at most 25%",
                  "at most 1 position at once", "half the plan's distance", "2R", "after 5 trading days",
                  "Sits out Risk-off days"):
        assert words in text, words
    assert p.label == "Mixed: Trend + Dip"


# --- The generator and the committed file -------------------------------------------------------------


def test_the_generator_makes_100_unique_valid_personas_covering_everything(tmp_path):
    gen = _generator()
    out = tmp_path / "personas.toml"
    gen.main([str(out)])
    personas, errors = load_personas(out)
    assert errors == [] and len(personas) == 100
    assert len({p.id for p in personas}) == len({p.name for p in personas}) == len({p.rules_key() for p in personas}) == 100
    covered = {s for p in personas for s in p.strategies}
    assert covered == set(STRATEGIES) and any(p.strategy == "mixed" for p in personas)
    risks = [p.risk_fraction for p in personas]
    assert min(risks) == 0.005 and max(risks) == 0.15
    gambler = next(p for p in personas if p.id == "all-in-alice")
    assert (gambler.risk_fraction, gambler.max_position_pct, gambler.max_positions) == (0.15, 1.0, 1)
    assert any(p.risk_fraction == 0.005 and p.max_position_pct == 0.1 for p in personas)
    assert {p.universe for p in personas} == {"all", "no_leveraged", "tech", "leveraged_only"}
    assert {p.stop_mult for p in personas} == {0.5, 1.0, 1.5}


def test_the_generator_is_deterministic(tmp_path):
    gen = _generator()
    assert gen.to_toml(gen.generate()) == gen.to_toml(gen.generate())


def test_the_committed_personas_file_is_the_generators_output():
    gen = _generator()
    assert (ROOT / "personas.toml").read_text(encoding="utf-8") == gen.to_toml(gen.generate())
    personas, errors = load_personas(ROOT / "personas.toml")
    assert errors == [] and len(personas) == 100


# --- Each strategy's picks ------------------------------------------------------------------------------


def _best(total, value=None, resilience=None):
    parts = [{"key": "value", "score": value}, {"key": "resilience", "score": resilience}]
    return {"total": total, "components": parts}


def ranked_meta():
    """AAA and BBB with buy plans, CCC on deck (ok), DDD on deck (wait); Best buys parts that rank them."""
    m = trend_meta()
    best = {"AAA": _best(60, value=40, resilience=90), "BBB": _best(80, value=70, resilience=20),
            "CCC": _best(70, value=95, resilience=50), "DDD": _best(90, value=99, resilience=99)}
    for row in m["trend"]:
        row["best"] = best[row["symbol"]]
    return m


def test_trend_buys_the_top_n_trend_picks():
    assert [c.symbol for c in traders.pick(ranked_meta(), "trend", 1)] == ["AAA"]
    assert [c.symbol for c in traders.pick(ranked_meta(), "trend", 5)] == ["AAA", "BBB"]
    assert traders.pick(ranked_meta(), "trend", 2)[1].why == "trend pick #2 of the top 2"


def test_on_deck_buys_only_go_on_deck_plans():
    picks = traders.pick(ranked_meta(), "on_deck", 5)
    assert [c.symbol for c in picks] == ["CCC"] and picks[0].plan["order"] == "close_above"


def test_best_top_ranks_by_the_combined_score_and_needs_a_go_plan():
    # DDD scores highest but its plan says wait
    assert [c.symbol for c in traders.pick(ranked_meta(), "best_top", 3)] == ["BBB", "CCC"]


def test_resilience_ranks_by_its_component():
    assert [c.symbol for c in traders.pick(ranked_meta(), "resilience", 2)] == ["AAA"]


def value_meta():
    """ranked_meta with discount ladders: AAA and CCC go, DDD fails its quality check."""
    m = ranked_meta()
    m["discount_plans"] = {
        "AAA": asdict(discount_plan("AAA", price=75.0, high_52w=100.0, atr=3.0)),
        "CCC": asdict(discount_plan("CCC", price=65.0, high_52w=100.0, atr=3.0)),
        "DDD": asdict(discount_plan("DDD", price=65.0, high_52w=100.0, atr=3.0, quality=(False, "no"))),
    }
    return m


def test_value_buys_discount_ladders_by_the_value_score():
    # the value strategy now trades discount ladders (it bought trend plans before); DDD's ladder isn't a go
    picks = traders.pick(value_meta(), "value", 3)
    assert [c.symbol for c in picks] == ["CCC", "AAA"] and picks[0].plan["style"] == "discount"
    assert picks[0].why == "discount ladder, value score 95, #1 of the top 3"
    assert traders.pick(ranked_meta(), "value", 3) == []


def test_a_value_persona_orders_every_tranche_and_keeps_its_ladder(conn):
    p = persona(strategy="value", risk_fraction=0.03, max_position_pct=0.3, stop_mult=1.0, top_n=1)
    m = value_meta()
    prices = {"CCC": 65.0, "QQQ": 500.0}
    traders.run(conn, pt(7, 0), m, view({s: flat(pt(7, 0), v) for s, v in prices.items()}), [p])
    orders = account_orders(conn, p.account)
    assert [(o["symbol"], o["style"], o["type"], o["price"]) for o in orders] == [
        ("CCC", "discount", "market", None), ("CCC", "discount", "market", None), ("CCC", "discount", "limit", 60.0)]
    assert {o["risk_fraction"] for o in orders} == {0.01} and all(o["position_cap"] == pytest.approx(0.1) for o in orders)
    traders.run(conn, pt(7, 5), m, view({s: flat(pt(7, 5), v) for s, v in prices.items()}), [p])
    assert sorted(pos["symbol"] for pos in open_positions(conn, p.account)) == ["CCC", "CCC"]
    # the next session CCC is no longer listed, but the ladder it holds still orders its last tranche
    m2 = ranked_meta()
    traders.run(conn, pt(7, 0, day=20), m2, view({s: flat(pt(7, 0, day=20), v) for s, v in prices.items()}), [p])
    later = [o for o in account_orders(conn, p.account) if o["session_date"] == "2026-11-20"]
    assert [(o["symbol"], o["type"], o["price"]) for o in later] == [("CCC", "limit", 60.0)]
    assert "a ladder it holds" in _lines(later[0], 1)[0]


def test_day_buys_fresh_day_picks_only():
    plans = {"XYZ": day_plan("XYZ"), "OLD": day_plan("OLD") | {"stale": True}, "ZZZ": day_plan("ZZZ")}
    m = meta(day_picks=["XYZ", "OLD", "ZZZ"], day_plans=plans)
    assert [c.symbol for c in traders.pick(m, "day", 3)] == ["XYZ", "ZZZ"]
    assert [c.symbol for c in traders.pick(m, "day", 1)] == ["XYZ"]


def test_leveraged_day_trades_only_sqqq_agq_ugl():
    plans = {s: day_plan(s) for s in ("SQQQ", "AGQ", "XYZ")}
    m = meta(day_picks=["XYZ"], day_plans=plans)
    assert [c.symbol for c in traders.pick(m, "leveraged_day", 3)] == ["SQQQ", "AGQ"]


def test_dip_buys_ok_fresh_dip_plans():
    m = meta(dip_picks=["DIPX"], dip_plans={"DIPX": DIP_PLAN}, dip=[DIP_ROW])
    assert [c.symbol for c in traders.pick(m, "dip", 3)] == ["DIPX"]
    stale = meta(dip_picks=["DIPX"], dip_plans={"DIPX": DIP_PLAN | {"stale": True}})
    assert traders.pick(stale, "dip", 3) == []


def test_universes():
    lev = {"SQQQ", "LEVX"}
    assert traders.in_universe(persona(universe="no_leveraged"), "LEVX", lev) is False
    assert traders.in_universe(persona(universe="no_leveraged"), "AAPL", lev) is True
    assert traders.in_universe(persona(universe="tech"), "NVDA", lev) is True
    assert traders.in_universe(persona(universe="tech"), "GLD", lev) is False
    assert traders.in_universe(persona(universe="leveraged_only"), "SQQQ", lev) is True
    assert traders.in_universe(persona(universe="leveraged_only"), "AAPL", lev) is False
    assert traders.leveraged({"trend": [{"symbol": "LEVX", "status": "leveraged"}]}) >= {"LEVX", "SQQQ"}


# --- Modifiers on the plan's levels ----------------------------------------------------------------------

PLAN = {"entry": 100.0, "stop": 98.0, "target": 105.0}


@pytest.mark.parametrize("mult, stop", [(0.5, 99.0), (1.0, 98.0), (1.5, 97.0)])
def test_stop_mult_scales_the_stop_distance(mult, stop):
    assert traders.levels(persona(stop_mult=mult), PLAN).stop == stop


@pytest.mark.parametrize("target, expect", [("plan", 105.0), ("none", None), (2.0, 104.0), (3.0, 106.0)])
def test_target_is_the_plans_none_or_a_multiple_of_the_risk(target, expect):
    assert traders.levels(persona(target=target), PLAN).target == expect


def test_an_r_target_uses_the_scaled_stop():
    assert traders.levels(persona(target=2.0, stop_mult=1.5), PLAN).target == 106.0  # 100 + 2 × 3


def test_a_stop_at_or_below_zero_is_no_order():
    assert traders.levels(persona(stop_mult=1.5), {"entry": 1.0, "stop": 0.2}) is None


# --- The cycle ------------------------------------------------------------------------------------------


def day_cycle_meta(symbols=("XYZ",), mood="Risk-on"):
    return meta(mood=mood, day_picks=list(symbols), day_plans={s: day_plan(s) for s in symbols})


def test_a_persona_starts_with_100k_and_places_its_day_order_with_its_log(conn):
    p = persona()
    traders.run(conn, pt(7, 0), day_cycle_meta(), view({"XYZ": flat(pt(7, 0), 100.5), "QQQ": flat(pt(7, 0), 500.0)}),
                [p])
    row = conn.execute("SELECT * FROM accounts WHERE name = 'persona:test-tom'").fetchone()
    assert (row["cash"], row["position_cap"], row["max_positions"]) == (100_000.0, 1.0, 3)
    [order] = account_orders(conn, p.account)
    assert (order["symbol"], order["style"], order["type"], order["price"], order["stop"], order["target"],
            order["risk_fraction"]) == ("XYZ", "day", "limit", 100.0, 99.0, 102.0, 0.01)
    why = _lines(order, 1)
    assert why[0] == "Test Tom (test-tom), Day rule: day pick #1 of the top 3"
    assert why[-1].startswith("Test Tom's modifiers: risk 1% · stop 1× the plan's distance")
    first = conn.execute("SELECT * FROM equity WHERE account = ?", (p.account,)).fetchone()
    assert (first["equity"], first["qqq"]) == (100_000.0, 500.0)


def test_a_persona_never_starts_on_a_non_trading_day(conn):
    traders.run(conn, pt(7, 0, 21), day_cycle_meta(), view({}), [persona()])  # a Saturday
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


def test_orders_only_in_the_window(conn):
    p = persona()
    traders.run(conn, pt(6, 45), day_cycle_meta(), view({"XYZ": flat(pt(6, 45), 100.5)}), [p])
    assert account_orders(conn, p.account) == []
    traders.run(conn, pt(12, 5), day_cycle_meta(), view({"XYZ": flat(pt(12, 5), 100.5)}), [p])
    assert account_orders(conn, p.account) == []


def test_fill_is_sized_on_the_personas_risk_and_cap(conn):
    p = persona(risk_fraction=0.02, max_position_pct=0.25)
    m = day_cycle_meta()
    traders.run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}), [p])
    traders.run(conn, pt(7, 5), m, view({"XYZ": flat(pt(7, 5), 99.8)}), [p])
    [position] = open_positions(conn, p.account)
    # risk 2% of $100k = $2,000 / ($99.85 - $99) → 2,352 shares; the 25% cap ($25,000 / $99.85) allows 250
    assert position["shares"] == 250
    sizing = _lines(position, 3)
    assert "risk budget: 2% = $2,000.00" in sizing
    assert any(line.startswith("position cap: 25% of equity = $25,000.00") for line in sizing)
    assert sizing[-2] == "chosen: 250 shares, limited by the position cap"


def test_max_positions_caps_new_orders(conn):
    p = persona(max_positions=2)
    traders.run(conn, pt(7, 0), day_cycle_meta(("AAA", "BBB", "CCC")), view({"AAA": flat(pt(7, 0), 100.5)}), [p])
    assert [o["symbol"] for o in account_orders(conn, p.account)] == ["AAA", "BBB"]


def test_universe_and_top_n_narrow_the_orders(conn):
    p = persona(universe="leveraged_only", strategy="mixed", mix=["day", "leveraged_day"], top_n=1)
    m = meta(day_picks=["AAA", "SQQQ"], day_plans={"AAA": day_plan("AAA"), "SQQQ": day_plan("SQQQ"),
                                                    "AGQ": day_plan("AGQ")})
    traders.run(conn, pt(7, 0), m, view({"AAA": flat(pt(7, 0), 100.5)}), [p])
    assert [o["symbol"] for o in account_orders(conn, p.account)] == ["SQQQ"]


def test_sitting_out_risk_off_means_no_new_buys(conn):
    out, stays = persona(sit_out_risk_off=True), persona(id="brave", name="Brave Bo", risk_fraction=0.02)
    traders.run(conn, pt(7, 0), day_cycle_meta(mood="Risk-off"), view({"XYZ": flat(pt(7, 0), 100.5)}), [out, stays])
    assert account_orders(conn, out.account) == [] and len(account_orders(conn, stays.account)) == 1


def test_day_positions_are_sold_on_the_last_bar(conn):
    p = persona()
    m = day_cycle_meta()
    traders.run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}), [p])
    traders.run(conn, pt(7, 5), m, view({"XYZ": flat(pt(7, 5), 100.0)}), [p])
    assert len(open_positions(conn, p.account)) == 1
    traders.run(conn, pt(12, 56), m, view({"XYZ": flat(pt(12, 55), 101.0)}), [p])
    [trade] = conn.execute("SELECT * FROM positions WHERE account = ?", (p.account,)).fetchall()
    assert (trade["status"], trade["exit_reason"]) == ("closed", "end of day")


def test_a_missed_day_exit_is_closed_late(conn):
    p = persona()
    m = day_cycle_meta()
    traders.run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}), [p])
    traders.run(conn, pt(7, 5), m, view({"XYZ": flat(pt(7, 5), 100.0)}), [p])
    traders.run(conn, pt(6, 35, 20), meta(), view({}, prices={"XYZ": 100.4}, closes={("XYZ", date(2026, 11, 19)): 100.6}), [p])
    [trade] = conn.execute("SELECT * FROM positions WHERE account = ?", (p.account,)).fetchall()
    assert trade["exit_reason"] == "end of day (late)"


def _trend_position(conn, p, at=pt(6, 40)):
    m = trend_meta(trend_picks=("AAA",), on_deck=())
    traders.run(conn, pt(7, 0), m, view({"AAA": flat(pt(7, 0), 100.0)}), [p])
    traders.run(conn, pt(7, 5), m, view({"AAA": flat(pt(7, 5), 100.0)}), [p])
    [position] = open_positions(conn, p.account)
    return position


def test_max_hold_days_is_a_time_stop(conn):
    p = persona(strategy="trend", max_hold_days=5, target="none")
    position = _trend_position(conn, p)
    assert position["style"] == "trend" and position["target"] is None
    # the 5th trading day after Thu Nov 19 is Fri Nov 27 (Thanksgiving is shut): sold on its last bar
    traders.run(conn, pt(9, 0, 27), meta(), view({"AAA": flat(pt(9, 0, 27), 101.0)}), [p])
    assert len(open_positions(conn, p.account)) == 1
    traders.run(conn, pt(9, 56, 27), meta(), view({"AAA": flat(pt(9, 55, 27), 101.0)}), [p])
    [trade] = conn.execute("SELECT * FROM positions WHERE account = ?", (p.account,)).fetchall()
    assert trade["exit_reason"] == "time stop" and "5 trading days" in _lines(trade, 5)[0]


def test_no_time_stop_without_max_hold_days_on_a_trend_position(conn):
    p = persona(strategy="trend", target="none")
    _trend_position(conn, p)
    traders.run(conn, pt(12, 56, 30), meta(), view({"AAA": flat(pt(12, 55, 30), 101.0)}), [p])
    assert len(open_positions(conn, p.account)) == 1


def test_trend_stops_trail_after_the_close(conn):
    p = persona(strategy="trend", target="none")
    position = _trend_position(conn, p)
    m = trend_meta(trend_picks=("AAA",), on_deck=())
    for row in m["trend"]:
        row.update(ma50=105.0, atr=2.0)
    traders.run(conn, pt(13, 5), m, view({}, closes={("AAA", date(2026, 11, 19)): 110.0}), [p])
    [after] = open_positions(conn, p.account)
    assert after["stop"] == 104.0 > position["stop"]


def test_the_two_accounts_never_touch_persona_rows(conn):
    p = persona()
    m = day_cycle_meta()
    simulate_run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}))  # personas.toml isn't in the test home
    traders.run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}), [p])
    assert {o["account"] for o in live_orders(conn)} == {"rules"}
    process_fills(conn, pt(7, 5), {"XYZ": flat(pt(7, 5), 99.8)}, {"XYZ": 99.8})
    assert open_positions(conn, p.account) == [] and len(open_positions(conn)) == 1
    assert len(live_orders(conn, p.account)) == 1


def test_a_failing_persona_is_rolled_back_and_the_rest_carry_on(conn, monkeypatch, caplog):
    good, bad = persona(id="good", name="Good Gus", risk_fraction=0.02), persona(id="bad", name="Bad Bo")
    real = traders.place_orders

    def place(connection, p, c):
        real(connection, p, c)
        if p.id == "bad":
            raise RuntimeError("boom")

    monkeypatch.setattr(traders, "place_orders", place)
    traders.run(conn, pt(7, 0), day_cycle_meta(), view({"XYZ": flat(pt(7, 0), 100.5)}), [bad, good])
    assert account_orders(conn, bad.account) == [] and len(account_orders(conn, good.account)) == 1
    assert conn.execute("SELECT COUNT(*) FROM accounts WHERE name = 'persona:bad'").fetchone()[0] == 0
    assert "persona:bad: this cycle was rolled back" in caplog.text


def test_ranks_are_kept_once_after_the_close(conn):
    a, b = persona(id="a", name="A"), persona(id="b", name="B", risk_fraction=0.02)
    traders.run(conn, pt(7, 0), meta(), view({"XYZ": flat(pt(7, 0), 100.5)}), [a, b])
    conn.execute("UPDATE accounts SET cash = 101000 WHERE name = 'persona:b'")
    conn.commit()
    traders.run(conn, pt(13, 5), meta(), view({}), [a, b])
    rows = conn.execute("SELECT session, account, rank FROM trader_ranks ORDER BY rank").fetchall()
    assert [tuple(r) for r in rows] == [("2026-11-19", "persona:b", 1), ("2026-11-19", "persona:a", 2)]
    conn.execute("UPDATE accounts SET cash = 99000 WHERE name = 'persona:b'")
    conn.commit()
    traders.run(conn, pt(13, 10), meta(), view({}), [a, b])
    assert conn.execute("SELECT rank FROM trader_ranks WHERE account = 'persona:b'").fetchone()[0] == 1


def test_the_simulation_runs_the_personas_from_personas_toml(conn, home):
    write_personas(home / "personas.toml", [BASE])
    simulate_run(conn, pt(7, 0), day_cycle_meta(), view({"XYZ": flat(pt(7, 0), 100.5)}))
    assert len(account_orders(conn, "persona:test-tom")) == 1 and len(account_orders(conn, "rules")) == 1


def test_a_broken_traders_pass_never_breaks_the_cycle(conn, home, monkeypatch, caplog):
    monkeypatch.setattr(traders, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    simulate_run(conn, pt(7, 0), day_cycle_meta(), view({"XYZ": flat(pt(7, 0), 100.5)}))
    assert len(account_orders(conn, "rules")) == 1 and "Traders personas could not run" in caplog.text


# --- Speed ----------------------------------------------------------------------------------------------

CYCLE_SECONDS_LIMIT = 3.0


def busy_meta():
    """Every strategy has something to buy: trend, on-deck, Best buys, value, resilience, day, leveraged, dip."""
    m = ranked_meta()
    symbols = [f"D{i}" for i in range(6)] + ["SQQQ", "AGQ", "UGL"]
    m["day_picks"] = symbols[:6]
    m["day_plans"] = {s: day_plan(s) for s in symbols}
    m["day"] = [{"symbol": s, "status": "ranked", "price": 100.2, "atr": 2.0, "score": 70.0, "passes_gate": True}
                for s in symbols]
    m["dip_picks"], m["dip_plans"], m["dip"] = ["DIPX"], {"DIPX": DIP_PLAN}, [DIP_ROW]
    m["mood"] = {"mood": "Mixed", "line": "Market: Mixed"}  # shorts trade on Mixed days too
    m["short_picks"] = ["S0", "S1", "S2"]
    m["short_plans"] = {s: short_plan(s) for s in m["short_picks"]}
    return m, [*symbols, "AAA", "BBB", "CCC", "DIPX", "S0", "S1", "S2"]


def test_a_cycle_for_the_100_personas_stays_fast(conn):
    personas, errors = load_personas(ROOT / "personas.toml")
    assert errors == [] and len(personas) == 100
    m, symbols = busy_meta()
    timings = []
    for minute in (0, 5, 10):  # placing orders, then filling them, then managing the positions
        now = pt(7, minute)
        bars = {s: flat(now, 99.9) for s in symbols}
        started = clock.perf_counter()
        traders.run(conn, now, m, view(bars, prices={**{s: 99.9 for s in symbols}, "QQQ": 500.0}), personas)
        timings.append(clock.perf_counter() - started)
    count = conn.execute("SELECT COUNT(*) FROM accounts WHERE name LIKE 'persona:%'").fetchone()[0]
    assert count == 100
    assert conn.execute("SELECT COUNT(*) FROM positions WHERE account LIKE 'persona:%'").fetchone()[0] > 50
    assert max(timings) < CYCLE_SECONDS_LIMIT, timings
    print(f"Traders cycle timings for 100 personas: {[round(t, 3) for t in timings]} s")


# --- Regime-aware personas ------------------------------------------------------------------------------


def test_regime_aware_is_optional_and_false_by_default(tmp_path):
    assert persona().regime_aware is False and persona(regime_aware=True).regime_aware is True
    with pytest.raises(PersonaError, match="regime_aware must be true or false"):
        persona(regime_aware="yes")
    # the trait is part of the rules: the same persona with and without it are two traders
    assert persona().rules_key() != persona(regime_aware=True).rules_key()


def test_rules_in_plain_english_say_whether_it_is_regime_aware():
    assert "Regime-aware: scales its risk with the market (Mixed 0.6×, Risk-off 0.4×)" in " ".join(
        rules_text(persona(regime_aware=True)))
    assert rules_text(persona())[-1] == "Not regime-aware: risks the same whatever the market."


def test_the_generator_makes_half_of_each_strategy_regime_aware():
    personas, _ = load_personas(ROOT / "personas.toml")
    assert sum(p.regime_aware for p in personas) == 50
    by_strategy = {}
    for p in personas:
        by_strategy.setdefault(p.strategy, []).append(p.regime_aware)
    for strategy, flags in by_strategy.items():
        assert abs(sum(flags) - (len(flags) - sum(flags))) <= 1, strategy
    assert all(("regime-aware" in p.bio.lower()) == p.regime_aware for p in personas)


def test_a_regime_aware_persona_scales_its_risk_and_trades_under_the_heat_cap(conn):
    aware, plain = persona(regime_aware=True), persona(id="plain-pam", name="Plain Pam")
    m = day_cycle_meta(mood="Mixed")
    traders.run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}), [aware, plain])
    [order] = account_orders(conn, aware.account)
    assert order["risk_fraction"] == pytest.approx(0.006) and order["heat_cap"] == 0.30
    assert _lines(order, 1)[-1] == (
        "Regime-aware: Mixed market: risk 0.6× · volatility unknown: risk 1.0× → 1% × 0.6 = 0.6% risk per trade"
    )
    [other] = account_orders(conn, plain.account)
    assert (other["risk_fraction"], other["heat_cap"]) == (0.01, None)
    assert not any("Regime-aware" in line for line in _lines(other, 1))


def test_a_regime_aware_persona_skips_a_buy_with_no_room_under_the_heat_cap(conn):
    aware = persona(regime_aware=True, risk_fraction=0.15)
    traders.run(conn, pt(6, 35), day_cycle_meta(), view({}), [aware])  # starts the account
    conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, entry_bar_ts, stop, "
        "initial_stop, status) VALUES (?, 'WIDE', 'trend', 10, 100.0, ?, ?, -3500.0, -3500.0, 'open')",
        (aware.account, pt(6, 35).isoformat(), pt(6, 35).isoformat()),
    )
    conn.commit()
    traders.run(conn, pt(7, 0), day_cycle_meta(), view({"XYZ": flat(pt(7, 0), 100.5)}), [aware])
    [order] = account_orders(conn, aware.account)
    assert order["status"] == "rejected" and order["status_reason"].startswith("portfolio heat ")
    traders.run(conn, pt(7, 5), day_cycle_meta(), view({"XYZ": flat(pt(7, 5), 100.5)}), [aware])
    assert len(account_orders(conn, aware.account)) == 1  # not tried again this session


# --- Shorts ------------------------------------------------------------------------------------------------------


def short_plan(symbol, *, entry=100.0, stop=104.0, target=92.0, kind="short_break", order="trigger"):
    return {"symbol": symbol, "style": "trend", "kind": kind, "status": "ok", "order": order, "entry": entry,
            "stop": stop, "target": target, "side": "short", "headline": f"Short below ${entry:.2f}",
            "rule": "trend short rule", "inputs": {}}


def short_meta(mood="Risk-off", symbols=("SHRT",)):
    m = meta(mood=mood)
    m["short_picks"] = list(symbols)
    m["short_plans"] = {s: short_plan(s) for s in symbols}
    return m


def test_can_short_is_optional_and_part_of_the_rules():
    assert persona().can_short is False and persona(can_short=True).can_short is True
    assert persona().rules_key() != persona(can_short=True).rules_key()
    with pytest.raises(PersonaError, match="can_short"):
        persona(can_short="yes")
    assert persona(strategy="short_trend").can_short is True  # a dedicated shorter always may short
    with pytest.raises(PersonaError, match="short_trend"):
        persona(strategy="short_trend", universe="leveraged_only")
    assert any("Sells short" in line for line in rules_text(persona(can_short=True)))


def test_short_levels_mirror_the_modifiers():
    plan = short_plan("X")
    lv = traders.levels(persona(stop_mult=0.5), plan)
    assert lv.stop == 102.0 and lv.target == 92.0
    lv = traders.levels(persona(stop_mult=1.5, target=2.0), plan)
    assert lv.stop == 106.0 and lv.target == 88.0  # 2R below: 100 − 2 × 6


def test_short_trend_sells_short_the_trend_shorts(conn):
    p = persona(id="bear", name="Bear Bo", strategy="short_trend")
    traders.run(conn, pt(7, 0), short_meta(), view({"SHRT": flat(pt(7, 0), 101.0)}), [p])
    [order] = account_orders(conn, p.account)
    assert (order["side"], order["type"], order["price"], order["stop"], order["target"]) == (
        "short", "trigger", 100.0, 104.0, 92.0)
    assert any("Sell short, cash-secured" in line for line in _lines(order, 1))
    traders.run(conn, pt(7, 5), short_meta(), view({"SHRT": flat(pt(7, 5), 99.5)}), [p])
    [position] = open_positions(conn, p.account)
    assert position["side"] == "short"


def test_a_can_short_persona_shorts_alongside_its_strategy_and_a_plain_one_does_not(conn):
    shorter, plain = persona(can_short=True), persona(id="long-lou", name="Long Lou")
    m = short_meta() | {"day_picks": ["XYZ"], "day_plans": {"XYZ": day_plan("XYZ")}}
    m["day"] = [{"symbol": "XYZ", "status": "ranked", "price": 100.2, "atr": 2.0, "score": 70.0, "passes_gate": True}]
    traders.run(conn, pt(7, 0), m, view({"XYZ": flat(pt(7, 0), 100.5)}), [shorter, plain])
    assert {(o["symbol"], o["side"]) for o in account_orders(conn, shorter.account)} == {("XYZ", "buy"), ("SHRT", "short")}
    assert {o["side"] for o in account_orders(conn, plain.account)} == {"buy"}


def test_a_day_trader_that_can_short_takes_the_day_shorts(conn):
    p = persona(can_short=True)
    m = meta(mood="Mixed")
    m["day_short_picks"] = ["DS"]
    m["day_short_plans"] = {"DS": short_plan("DS") | {"style": "day", "stale": False}}
    traders.run(conn, pt(7, 0), m, view({"DS": flat(pt(7, 0), 100.5)}), [p])
    [order] = account_orders(conn, p.account)
    assert (order["side"], order["style"]) == ("short", "day")


def test_sitting_out_risk_off_still_shorts(conn):
    p = persona(can_short=True, sit_out_risk_off=True)
    traders.run(conn, pt(7, 0), short_meta("Risk-off") | {"day_picks": ["XYZ"], "day_plans": {"XYZ": day_plan("XYZ")}},
                view({"XYZ": flat(pt(7, 0), 100.5)}), [p])
    assert [o["side"] for o in account_orders(conn, p.account)] == ["short"]


def test_a_regime_aware_shorter_sizes_by_the_short_factors_and_skips_risk_on(conn):
    p = persona(strategy="short_trend", regime_aware=True, risk_fraction=0.02)
    traders.run(conn, pt(7, 0), short_meta("Risk-on"), view({"SHRT": flat(pt(7, 0), 101.0)}), [p])
    assert account_orders(conn, p.account) == []
    traders.run(conn, pt(7, 5), short_meta("Mixed"), view({"SHRT": flat(pt(7, 5), 101.0)}), [p])
    [order] = account_orders(conn, p.account)
    assert order["risk_fraction"] == pytest.approx(0.012) and order["heat_cap"] == 0.30
    assert "short risk 0.6×" in _lines(order, 1)[-1]


def test_shorts_never_take_a_leveraged_fund_or_a_name_held_long(conn):
    p = persona(strategy="short_trend")
    traders.run(conn, pt(7, 0), short_meta(symbols=("SQQQ", "SHRT")), view({"SHRT": flat(pt(7, 0), 101.0)}), [p])
    assert [o["symbol"] for o in account_orders(conn, p.account)] == ["SHRT"]


def test_the_generator_marks_25_shorters_8_of_them_short_trend():
    personas, _ = load_personas(ROOT / "personas.toml")
    assert sum(p.can_short for p in personas) == 25
    assert sum(p.strategy == "short_trend" for p in personas) == 8
    assert all(p.universe != "leveraged_only" for p in personas if p.can_short)
