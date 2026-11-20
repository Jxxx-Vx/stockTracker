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
