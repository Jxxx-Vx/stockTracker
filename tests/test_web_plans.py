"""The page's plan helpers in web/js/util.js, run in Node: the plan that fits best (the server's plan_choice), its
alternates and note, and a discount plan's card with its ladder. Skipped when Node isn't installed."""

import json
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from tracker.plans import discount_plan, dip_plan, trend_plan

UTIL = Path(__file__).resolve().parent.parent / "web" / "js" / "util.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node isn't installed")

SCRIPT = r"""
const u = await import(process.argv[1]);
const data = JSON.parse(process.argv[2]);
const pick = s => { const b = u.bestPlan(data, s); return { kind: b.kind, headline: b.plan?.headline ?? null,
  alternates: b.alternates.map(a => a.kind), note: b.note }; };
const card = u.planCard(data.discount_plans.DISC, 'Discount plan');
console.log(JSON.stringify({ disc: pick('DISC'), knife: pick('KNIFE'), old: pick('OLD'), card }));
"""


def run(data):
    out = subprocess.run([NODE, "--input-type=module", "-e", SCRIPT, UTIL.as_uri(), json.dumps(data)],
                         capture_output=True, text=True, check=True, encoding="utf-8")
    return json.loads(out.stdout)


def test_best_plan_follows_the_servers_choice_and_the_discount_card_shows_its_ladder():
    disc = asdict(discount_plan("DISC", price=75.0, high_52w=100.0, atr=3.0, quality=(True, "quality 90")))
    no_buy = asdict(trend_plan("DISC", "Downtrend", price=75.0, ma50=85.0, ma200=95.0, atr=3.0, low_20d=70.0))
    dip = asdict(dip_plan("DISC", day_high=100.0, low_10d=97.1, atr=4.0, ma20=110.1))
    data = {
        "trend_plans": {"DISC": no_buy, "KNIFE": no_buy, "OLD": no_buy},
        "dip_plans": {"DISC": dip, "OLD": dip},
        "discount_plans": {"DISC": disc},
        "dip_picks": ["OLD"],
        "plan_choice": {"DISC": {"style": "discount", "alternates": ["dip"], "note": ""},
                        "KNIFE": {"style": "trend", "alternates": [], "note": "a falling knife"}},
    }
    out = run(data)
    assert out["disc"] == {"kind": "discount", "headline": disc["headline"], "alternates": ["dip"], "note": ""}
    assert out["knife"] == {"kind": "trend", "headline": no_buy["headline"], "alternates": [], "note": "a falling knife"}
    assert out["old"]["kind"] == "dip"  # no choice from the server: the old rule
    card = out["card"]
    assert '<table class="ladder">' in card and card.count('<tr class="now">') == 1
    for words in ("$80.00", "$70.00", "$60.00", "Sell half at", "Average cost", "52-week high", "buy now"):
        assert words in card, words


# --- Your position (plan.mine from tracker/mysize.py) -----------------------------------------------------------

CARD_SCRIPT = r"""
const u = await import(process.argv[1]);
const plans = JSON.parse(process.argv[2]);
console.log(JSON.stringify(plans.map(p => u.planCard(p, 'Plan'))));
"""


def cards(plans):
    out = subprocess.run([NODE, "--input-type=module", "-e", CARD_SCRIPT, UTIL.as_uri(), json.dumps(plans)],
                         capture_output=True, text=True, check=True, encoding="utf-8")
    return json.loads(out.stdout)


def test_the_discount_card_shows_your_position_with_shares_and_cost_in_the_ladder():
    from tracker import mysize

    prefs = {"account_size": 140000.0, "max_per_stock_pct": 10.0, "risk_per_trade_pct": 2.0, "scale_for_market": True}
    disc = asdict(discount_plan("DISC", price=65.0, high_52w=100.0, atr=3.0, quality=(True, "quality 90")))
    disc["mine"] = mysize.position(disc, prefs, scale=(0.4, ["0.4× for Risk-off"]), stats=mysize.load_stats())
    trend = asdict(trend_plan("UP", "Uptrend", price=101.0, ma50=100.0, ma200=90.0, atr=2.0, low_20d=95.0))
    trend["mine"] = {"hint": mysize.HINT}
    [card, hinted] = cards([disc, trend])
    mine = disc["mine"]
    assert "<h4>Your position</h4>" in card and "scaled 0.4× for Risk-off · limited by" in card
    assert mine["buy_line"] in card and mine["compact"] in card
    assert 'class="mine-c c-only"' in card and 'class="mine c-hide"' in card
    assert "Your shares</th><th class=\"num\">Cost</th>" in card
    for step in mine["steps"]:
        assert f'<td class="num">{step["shares"]}</td>' in card
    for words in ("Average cost", "Break-even", "Reward : risk", "At the stop", "sell half", "old high",
                  "Past results for this plan type: wins", "survivorship", "Of the account"):
        assert words in card, words
    assert '<p class="mine-hint">Set your account size in Settings to see shares</p>' in hinted
    assert "Your position" not in hinted


def test_your_position_text_is_escaped():
    trend = asdict(trend_plan("UP", "Uptrend", price=101.0, ma50=100.0, ma200=90.0, atr=2.0, low_20d=95.0))
    evil = "<img src=x onerror=alert(1)>"
    trend["mine"] = {
        "shares": 3, "cost": 300.0, "average": 100.0, "break_even": 100.1, "reward_risk": None, "notes": [evil],
        "buy_line": evil, "compact": evil, "steps": [], "limited_by": "risk",
        "levels": [{"key": "stop", "label": evil, "note": evil, "price": 90.0, "pnl": -30.0, "pct_position": -0.1,
                    "pct_account": -0.001}],
        "expected": {"type": None, "line": evil},
    }
    [card] = cards([trend])
    assert "<img" not in card and "&lt;img src=x onerror=alert(1)&gt;" in card
    assert "no fixed target" in card and "−$30" in card


# --- Shorts -----------------------------------------------------------------------------------------------------

SHORT_SCRIPT = r"""
const u = await import(process.argv[1]);
const data = JSON.parse(process.argv[2]);
const b = u.bestPlan(data, 'DOWN');
console.log(JSON.stringify({ kind: b.kind, title: u.PLAN_TITLES[b.kind], card: u.planCard(b.plan, u.PLAN_TITLES[b.kind]),
  chip: u.sideChip('short'), none: u.sideChip('long'), cover: u.isShort({ side: 'cover' }) }));
"""


def test_a_short_plan_card_reads_as_a_short():
    from tracker.plans import trend_short_plan
    short = asdict(trend_short_plan("DOWN", "Downtrend", price=95.0, ma50=97.0, atr=4.0, low_20d=90.0))
    no_buy = asdict(trend_plan("DOWN", "Downtrend", price=95.0, ma50=97.0, ma200=110.0, atr=4.0, low_20d=90.0))
    data = {"trend_plans": {"DOWN": no_buy}, "short_plans": {"DOWN": short},
            "plan_choice": {"DOWN": {"style": "short", "alternates": [], "note": ""}}}
    out = subprocess.run([NODE, "--input-type=module", "-e", SHORT_SCRIPT, UTIL.as_uri(), json.dumps(data)],
                         capture_output=True, text=True, check=True, encoding="utf-8")
    got = json.loads(out.stdout)
    assert got["kind"] == "short" and got["title"] == "Short plan"
    card = got["card"]
    for words in ("short-plan", "side-short", "Short at", "$97.00", "Cover at", "$93.00", "Stop", "$99.00"):
        assert words in card, words
    assert "Buy at" not in card and "Target" not in card
    assert "Short" in got["chip"] and got["none"] == "" and got["cover"] is True


def _tracker_module(tmp_path) -> Path:
    """web/js/accounts.js's position tracker on its own: the function and the few helpers it uses, cut from the file
    (the whole tab needs the page to load), importing util.js as the page does."""
    src = (UTIL.parent / "accounts.js").read_text(encoding="utf-8")
    start = src.index("/** The tracker bar for an open position")
    end = src.index("export function paneHtml(")
    helpers = [line for line in src.splitlines() if line.startswith(("const MINUS", "export const signedMoney", "const clamp"))]
    updown = src[src.index("export function upDown"):src.index("/** The server's change over the latest session")]
    body = chr(10).join([f"import {{ esc, money, pct }} from '{UTIL.as_uri()}';", *helpers, updown, src[start:end]])
    path = tmp_path / "tracker.mjs"
    path.write_text(body, encoding="utf-8")
    return path


TRACKER_SCRIPT = r"""
const a = await import(process.argv[1]);
console.log(JSON.stringify(a.positionTracker(JSON.parse(process.argv[2]))));
"""


def test_a_short_tracker_runs_from_the_stop_above_to_the_cover_below(tmp_path):
    module = _tracker_module(tmp_path)
    r = {"side": "short", "entry": 100.0, "price": 96.0, "stop": 104.0, "initial_stop": 104.0, "target": 92.0,
         "pnl": 400.0, "pnl_pct": 0.04, "r_multiple": 1.0, "to_stop": 0.083, "to_target": 0.042, "held": "1h",
         "reserve": 9600.0}
    out = subprocess.run([NODE, "--input-type=module", "-e", TRACKER_SCRIPT, module.as_uri(), json.dumps(r)],
                         capture_output=True, text=True, check=True, encoding="utf-8")
    html = json.loads(out.stdout)
    # stop at the left end, the entry a third along (100 between 104 and 92), the price two thirds along
    assert 'class="pt-stop" style="left:0.00%"' in html
    assert 'class="pt-entry" style="left:33.33%"' in html
    assert 'class="pt-now" style="left:66.67%"' in html
    assert "Stop loss ▲ above" in html and "Cover at ▼ below" in html
    assert "pt-fill up" in html and "Cash reserve" in html
    long = r | {"side": "long", "stop": 96.0, "initial_stop": 96.0, "target": 108.0, "price": 104.0}
    out = subprocess.run([NODE, "--input-type=module", "-e", TRACKER_SCRIPT, module.as_uri(), json.dumps(long)],
                         capture_output=True, text=True, check=True, encoding="utf-8")
    html = json.loads(out.stdout)
    assert 'class="pt-stop" style="left:0.00%"' in html and 'class="pt-now" style="left:66.67%"' in html
    assert "▲ above" not in html and ">Target<" in html
