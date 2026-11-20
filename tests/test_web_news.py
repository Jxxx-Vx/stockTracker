"""Behaviour of web/js/newsgroup.js, run in Node: the fund-holdings noise patterns, the time groups (PT days) and
the Top stories pick. Skipped when Node isn't installed; the page itself is checked by eye."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

GROUPING = Path(__file__).resolve().parent.parent / "web" / "js" / "newsgroup.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node isn't installed")

NOISE = [
    "Apple Inc. $AAPL Holdings Trimmed by Convergence Financial LLC",
    "NVIDIA Co. (NASDAQ:NVDA) Shares Bought by Smith & Co",
    "Acme Advisors Position Lessened in Microsoft",
    "XYZ Capital stake raised in GE Aerospace",
    "Fund Buys 12,345 Shares of Tesla Inc",
    "Firm SELLS 900 shares of Amazon",
    "Holdings Increased in AMD by Big Bank",
    "Shares Acquired by Pension Fund in Meta",
]
REAL = [
    "Apple unveils new iPhone",
    "Nvidia shares jump after earnings",
    "Microsoft raises dividend",
    "Tesla stake in battery maker draws scrutiny",
    "Holdings company Berkshire posts record profit",
    "Investors bought shares of Amazon ahead of earnings",
]
NOW = "2026-11-19T13:45:00Z"  # 05:45 PT

SCRIPT = r"""
const g = await import(process.argv[2]);
const [noise, real, now] = JSON.parse(process.argv[3]);
const at = minutes => new Date(Date.parse(now) - minutes * 60000).toISOString();
const rows = [
  { id: 'a1', title: 'Apple news', tickers: ['AAPL'], published: at(5) },
  { id: 'a2', title: 'Apple older', tickers: ['AAPL'], published: at(90) },
  { id: 'n1', title: 'Fund Buys 1,000 Shares of NVDA', tickers: ['NVDA'], published: at(2) },
  { id: 'n2', title: 'Nvidia real story', tickers: ['NVDA'], published: at(300) },
  { id: 'k1', title: 'Key Apple story', tickers: ['AAPL'], published: at(2000), key: true },
  { id: 'm1', title: 'Both names', tickers: ['AAPL', 'MSFT'], published: at(30) },
  { id: 'g1', title: 'GE Holdings Lifted by X', tickers: ['GE'], published: at(10) },
];
const top = g.topStories(rows).map(r => r.id);
const groups = g.latestGroups(rows, now, new Set(g.topStories(rows))).map(x => [x.id, x.stories.map(r => r.id), x.noise.map(r => r.id)]);
console.log(JSON.stringify({
  noise: noise.map(g.isNoise), real: real.map(g.isNoise), empty: [g.isNoise(null), g.isNoise('')],
  when: [at(59), at(61), at(5 * 60 + 40), at(5 * 60 + 50), at(29 * 60 + 40), at(29 * 60 + 50), 'nope'].map(i => g.groupOf(i, now)),
  top, groups,
}));
"""


@pytest.fixture(scope="module")
def results(tmp_path_factory) -> dict:
    script = tmp_path_factory.mktemp("node") / "news.mjs"
    script.write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(
        [NODE, str(script), GROUPING.as_uri(), json.dumps([NOISE, REAL, NOW])],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == "", done.stderr
    return json.loads(done.stdout)


def test_fund_holdings_filings_are_noise(results):
    assert results["noise"] == [True] * len(NOISE)


def test_real_headlines_are_not_noise(results):
    assert results["real"] == [False] * len(REAL)
    assert results["empty"] == [False, False]


def test_time_groups_follow_pt_days(results):
    # 05:45 PT: under an hour, earlier today, just after and just before PT midnight, the day before, unreadable
    assert results["when"] == ["hour", "today", "today", "yesterday", "yesterday", "earlier", "earlier"]


def test_top_stories_are_key_first_then_one_real_headline_per_ticker(results):
    # k1 is key; a1 is AAPL's newest; n1 is a filing, so NVDA gets n2; m1 adds MSFT; GE has only a filing
    assert results["top"] == ["k1", "a1", "m1", "n2"]


def test_latest_groups_leave_out_top_stories_and_fold_the_filings(results):
    assert results["groups"] == [["hour", [], ["n1", "g1"]], ["today", ["a2"], []]]
