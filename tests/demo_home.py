"""A filled home for building and checking the page by eye: the fakes' snapshot, hostile text wherever untrusted
text reaches the page, two dip buys (one a skip), and both simulated accounts with trades made through the engine.

    python -m tests.demo_home <folder>

then run `python server.py --no-loop` with STOCKTRACKER_HOME set to that folder. Every hostile bit must show as
plain text, or as a dropped link: a headline titled with an <img onerror>, a headline linking to javascript:, the
analysis and a ticker note with HTML and a javascript: link, an order reason holding HTML, and a Traders persona
whose name and bio hold HTML.

The Traders personas (the project's personas.toml plus the hostile one) trade the same two days through
tracker.traders, on day plans made around each cycle's prices, the snapshot's trend plans and the dip buys, so the
Traders tab has open positions above and below their entry, trades, ranks at both closes and a crowd.
"""

import argparse
import json
import math
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from sqlite3 import Connection

from tests.fakes import FAKE_NOW, make_home_snapshot
from tracker import traders
from tracker.config import ROOT
from tracker.personas import load_personas
from tracker.plans import Plan, trend_plan
from tracker.simulate import MarketView
from tracker.accounts import Bar, connect, ensure_started, place_order, process_fills, record_equity, record_rejected
from tracker.dips import DIP_TAG
from tracker.market import BAR, ET, PT, previous_trading_day
from tracker.plans import dip_plan
from tracker.snapshot import SNAPSHOT_FILE, Loaded, atomic_write_text, load_snapshot

FIXTURES = Path(__file__).parent / "fixtures"
HOME_VARIABLE = "STOCKTRACKER_HOME"
IMG_TITLE = "<img src=x onerror=alert(1)> Upco soars"
JAVASCRIPT_TITLE = "Downco Holdings recall widens"
BOLD_REASON = "<b>bold</b> reason"
HOSTILE_ANALYSIS = (
    "A feed tried to slip in a script, <script>alert(1)</script>, and a link that must not run: "
    "[click](javascript:alert(1)).\n\n"
)
HOSTILE_NOTE = " <img src=x onerror=alert(1)> [click](javascript:alert(1))"
WATCHLIST = ("UPCO", "DOWNCO", "NEWCO", "LEVX")
PRICED = (*WATCHLIST, "QQQ")
WIGGLE = 0.004  # each cycle's prices sway this much around the day's close, so the equity lines move
BAR_SPREAD = 0.01  # a bar's high and low around its close
RESEARCH_SOURCE = "research 06:10 PT"


def _every_five_minutes(start: time, count: int) -> list[time]:
    first = datetime.combine(date.min, start)
    return [(first + i * BAR).time() for i in range(count)]


# The PT times the loop ran a cycle: on the first day the PC came on late in the session, and on the second it
# slept from 7:20 to 9:00 AM, which leaves a gap in the equity chart.
FIRST_DAY_CYCLES = _every_five_minutes(time(11, 25), 20)
SECOND_DAY_CYCLES = _every_five_minutes(time(6, 35), 10) + _every_five_minutes(time(9, 0), 10)


def build(home: Path, now: datetime = FAKE_NOW) -> None:
    """Fill `home`, a new or empty folder, with the demo data as of `now`."""
    home = Path(home)
    if home.exists() and any(home.iterdir()):
        raise FileExistsError(f"{home} is not empty: the demo home goes in a new or empty folder")
    home.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURES / "watchlist_test.toml", home / "watchlist.toml")
    with _home(home):
        if not make_home_snapshot(home, now):
            raise RuntimeError("the fakes' snapshot was not saved")
        _add_headlines(home, now)
        _add_dips(home)
        _write_analysis(home)
        _trade(home, now)
        _traders(home, now)


@contextmanager
def _home(home: Path) -> Iterator[None]:
    """STOCKTRACKER_HOME set to `home` while the block runs."""
    previous = os.environ.get(HOME_VARIABLE)
    os.environ[HOME_VARIABLE] = str(home)
    try:
        yield
    finally:
        if previous is None:
            del os.environ[HOME_VARIABLE]
        else:
            os.environ[HOME_VARIABLE] = previous


# --- Hostile text -----------------------------------------------------------------------


def _headline(title: str, source: str, url: str, published: datetime, compound: float) -> dict:
    """A headline as the snapshot saves it."""
    return {"title": title, "source": source, "url": url, "published": published.isoformat(), "compound": compound}


def _add_headlines(home: Path, now: datetime) -> None:
    """A headline whose title carries an <img onerror>, and one that links to javascript:."""
    path = home / "data" / SNAPSHOT_FILE
    meta = json.loads(path.read_text(encoding="utf-8"))
    published = now.astimezone(timezone.utc)
    meta["headlines"]["UPCO"].append(
        _headline(IMG_TITLE, "Example Wire", "https://example.com/UPCO/3", published - timedelta(minutes=30), 0.6)
    )
    meta["headlines"]["DOWNCO"].append(
        _headline(JAVASCRIPT_TITLE, "Unknown Feed", "javascript:alert(1)", published - timedelta(minutes=45), -0.4)
    )
    atomic_write_text(path, json.dumps(meta, indent=1))


# --- Dip buys -------------------------------------------------------------------------------

# The fakes have no oversold name, so two are made dip buys by hand: DOWNCO with a valid plan, and UPCO (also the
# trend pick, so its pane shows both plan cards) whose 20-day target sits under the entry, a skip.
DIP_PICKS = {
    "DOWNCO": {
        "score": 71.5, "rsi": 24.0, "points": {"oversold": 22.0, "long_term": 28.0, "news": 6.5, "bounce": 15.0},
        "reason": "RSI 24 · −21% vs 50-day · 200-day rising · bounced",
        "plan": {"day_high": 75.75, "low_10d": 74.25, "atr": 2.02, "ma20": 86.31},
    },
    "UPCO": {
        "score": 58.0, "rsi": 33.0, "points": {"oversold": 4.0, "long_term": 30.0, "news": 9.0, "bounce": 15.0},
        "reason": "RSI 33 · −4% vs 50-day · +33% vs 200-day · bounced",
        "plan": {"day_high": 123.67, "low_10d": 118.0, "atr": 2.4, "ma20": 119.03},
    },
}
DIP_CHECKS = [
    ("Oversold", "RSI {rsi:.1f} ≤ 35 and price under the 50-day − 1.5 × ATR"),
    ("Long-term intact", "200-day rising"),
    ("News not negative", "news tone: little news"),
    ("Bounce", "last close above the one before it"),
]


def _add_dips(home: Path) -> None:
    """DIP_PICKS as the snapshot's dip buys, with their dip rows and dip plans."""
    path = home / "data" / SNAPSHOT_FILE
    meta = json.loads(path.read_text(encoding="utf-8"))
    rows = {row["symbol"]: row for row in meta["dip"]}
    for symbol, pick in DIP_PICKS.items():
        rows[symbol].update(
            qualifies=True, score=pick["score"], rsi=pick["rsi"], points=pick["points"], reason=pick["reason"],
            tag=DIP_TAG, checks=[{"label": label, "ok": True, "text": text.format(**pick)} for label, text in DIP_CHECKS],
        )
        plan = dip_plan(symbol, **pick["plan"])
        plan.inputs["session"] = meta["session_date"]
        plan.for_next_session = True
        meta["dip_plans"][symbol] = asdict(plan) | {"stale": False}
    meta["dip_picks"] = list(DIP_PICKS)
    atomic_write_text(path, json.dumps(meta, indent=1))


def _write_analysis(home: Path) -> None:
    """The fixture's analysis with HTML and a javascript: link in the Overview part and in UPCO's ticker note."""
    text = (FIXTURES / "analysis_good.md").read_text(encoding="utf-8")
    for anchor, before, after in (
        ("## Stories behind the news", HOSTILE_ANALYSIS, ""),
        ("**Verdict** Buy on a pullback.", "", HOSTILE_NOTE),
    ):
        if anchor not in text:
            raise ValueError(f"analysis_good.md no longer has {anchor!r}")
        text = text.replace(anchor, before + anchor + after, 1)
    atomic_write_text(home / "analysis.md", text)


# --- Trades -------------------------------------------------------------------------------

Prices = dict[str, float]


def _pt(day: date, moment: time) -> datetime:
    return datetime.combine(day, moment, tzinfo=PT)


def _day_close(loaded: Loaded, symbol: str, day: date) -> float:
    daily = loaded.daily_for(symbol)
    return float(daily["close"][daily.index.date == day].iloc[-1])


def _bar(start: datetime, price: float) -> Bar:
    return Bar(start, price, price * (1 + BAR_SPREAD), price * (1 - BAR_SPREAD), price)


def _cents(value: float) -> float:
    return round(value, 2)


def _day_trades(conn: Connection, at: datetime, prices: Prices) -> None:
    """A day trade in each account: the Rules one reaches its target on the next bar, Claude's its stop."""
    p = prices["LEVX"]
    place_order(
        conn, "rules", symbol="LEVX", side="buy", style="day", type="market", price=None, stop=_cents(p * 0.98),
        target=_cents(p * 1.005), cap=_cents(p * 1.003), expires="today", session_date=at.date(),
        reason="Up trend: buy now, stop under the window's low", source="rules",
        why=["Day plan, up trend: buy now", "LEVX is in play: up 4.0% on 3.0× its usual volume"],
        where=["buy now, up to the plan's cap"], now=at,
    )
    p = prices["DOWNCO"]
    place_order(
        conn, "claude", symbol="DOWNCO", side="buy", style="day", type="market", price=None,
        stop=_cents(p * 0.995), target=_cents(p * 1.03), expires="today", session_date=at.date(),
        reason="Bounce off the 20-day low", source=RESEARCH_SOURCE,
        why=["Claude: Bounce off the 20-day low", "Claude acted without a rule plan"], where=["market order"], now=at,
    )


def _trend_buys(conn: Connection, at: datetime, prices: Prices) -> None:
    """A trend buy in each account, placed once the day trades have closed and freed the cash; both stay open."""
    p = prices["UPCO"]
    place_order(
        conn, "rules", symbol="UPCO", side="buy", style="trend", type="limit", price=_cents(p), stop=_cents(p * 0.95),
        target=None, expires="gtc", session_date=at.date(), reason="Trend plan: buy zone near the 50-day",
        source="rules", why=["Trend plan, buy zone near the 50-day"], where=["limit at the 50-day average"], now=at,
    )
    p = prices["NEWCO"]
    place_order(
        conn, "claude", symbol="NEWCO", side="buy", style="trend", type="limit", price=_cents(p),
        stop=_cents(p * 0.94), target=None, expires="gtc", session_date=at.date(), reason=BOLD_REASON,
        source=RESEARCH_SOURCE, why=[f"Claude: {BOLD_REASON}", "Claude acted without a rule plan"],
        where=["limit at the last close"], now=at,
    )


def _second_day_orders(conn: Connection, at: datetime, prices: Prices) -> None:
    """Orders that stay live (their levels are never reached) and one rejection in each account: the Rules one
    by the engine at the fill (UPCO is already held), Claude's when its orders were handed over."""
    p = prices["NEWCO"]
    place_order(
        conn, "rules", symbol="NEWCO", side="buy", style="trend", type="trigger", price=_cents(p * 1.05),
        stop=_cents(p * 0.95), target=None, expires="gtc", session_date=at.date(),
        reason="Trend plan: on deck, buy above the trigger", source="rules",
        why=["Trend plan, on deck: buy when it clears its trigger"], where=["trigger 5% above the last close"], now=at,
    )
    p = prices["UPCO"]
    place_order(
        conn, "rules", symbol="UPCO", side="buy", style="trend", type="limit", price=_cents(p), stop=_cents(p * 0.95),
        target=None, expires="gtc", session_date=at.date(), reason="Trend plan: buy zone near the 50-day",
        source="rules", why=["Trend plan, buy zone near the 50-day"], where=["limit at the 50-day average"], now=at,
    )
    place_order(
        conn, "claude", symbol="UPCO", side="buy", style="trend", type="limit", price=_cents(p * 0.9),
        stop=_cents(p * 0.85), target=None, expires="gtc", session_date=at.date(), reason="Wait for a deep pullback",
        source=RESEARCH_SOURCE, why=["Claude: Wait for a deep pullback", "Claude acted without a rule plan"],
        where=["limit 10% under the last close"], now=at,
    )
    record_rejected(
        conn, "claude", symbol="LEVX", reason="Ride silver into next week", source=RESEARCH_SOURCE,
        why_not="leveraged funds are day trades only", now=at, style="trend",
        entry={"style": "trend", "order": "limit", "price": _cents(prices["LEVX"]), "stop": 1.0, "expires": "gtc"},
    )


def _trade(home: Path, now: datetime) -> None:
    """Two days of loop cycles before `now`, each placing the orders due at its bar, filling them on that bar
    and recording both accounts' equity."""
    loaded = load_snapshot(home / "data")
    second = previous_trading_day(now.astimezone(ET).date())
    first = previous_trading_day(second)
    placing: dict[datetime, Callable[[Connection, datetime, Prices], None]] = {
        _pt(first, time(11, 20)): _day_trades,
        _pt(first, time(11, 30)): _trend_buys,
        _pt(second, time(6, 30)): _second_day_orders,
    }
    conn = connect()
    try:
        ensure_started(conn, _pt(first, time(11, 20)))
        for day, cycles in ((first, FIRST_DAY_CYCLES), (second, SECOND_DAY_CYCLES)):
            for i, moment in enumerate(cycles):
                cycle = _pt(day, moment)
                bar_start = cycle - BAR
                sway = 1 + WIGGLE * math.sin(i / 3)
                prices = {symbol: _day_close(loaded, symbol, day) * sway for symbol in PRICED}
                if bar_start in placing:
                    placing[bar_start](conn, bar_start, prices)
                process_fills(conn, cycle, {symbol: _bar(bar_start, prices[symbol]) for symbol in WATCHLIST}, prices)
                record_equity(conn, cycle, prices)
    finally:
        conn.close()


# --- Traders ---------------------------------------------------------------------------------

HOSTILE_PERSONA = """
[[persona]]
id = "html-harry"
name = "<b>Html</b> Harry"
bio = "<img src=x onerror=alert(1)> Buys the top 2 trend picks, risks 2%."
strategy = "trend"
risk_fraction = 0.021
max_position_pct = 0.5
max_positions = 2
stop_mult = 1.0
target = "none"
max_hold_days = "none"
sit_out_risk_off = false
universe = "all"
top_n = 2
"""


def _day_plans(prices: Prices, session: date) -> dict:
    """An "ok" up-case day plan around each watchlist price: a limit at the price, stop 1% under, target 2% over."""
    plans = {}
    for symbol in WATCHLIST:
        p = prices[symbol]
        plan = Plan(symbol, "day", "up", "ok", order="limit", entry=_cents(p), stop=_cents(p * 0.99),
                    target=_cents(p * 1.02), risk_pct=0.01, reward_risk=2.0, headline=f"Pullback buy at ${p:,.2f}",
                    rule=f"{symbol}: pull back to VWAP, stop under the window's low",
                    inputs={"vwap": _cents(p), "slope": 0.004, "window_low": _cents(p * 0.995),
                            "window_high": _cents(p * 1.01), "window_bars": 24, "session": session.isoformat()})
        plans[symbol] = asdict(plan) | {"stale": False}
    return plans


def _traders(home: Path, now: datetime) -> None:
    """The personas over the same two days: orders, fills and exits each cycle, and the after-the-close step."""
    text = (ROOT / "personas.toml").read_text(encoding="utf-8") + HOSTILE_PERSONA
    atomic_write_text(home / "personas.toml", text)
    personas, errors = load_personas(home / "personas.toml")
    if errors:
        raise ValueError(f"the demo personas don't load: {errors}")
    loaded = load_snapshot(home / "data")
    second = previous_trading_day(now.astimezone(ET).date())
    first = previous_trading_day(second)
    conn = connect()
    try:
        for day, cycles in ((first, FIRST_DAY_CYCLES), (second, SECOND_DAY_CYCLES)):
            closes = {symbol: _day_close(loaded, symbol, day) for symbol in PRICED}
            for i, moment in enumerate(cycles):
                cycle = _pt(day, moment)
                bar_start = cycle - BAR
                sway = 1 + WIGGLE * math.sin(i / 3 + (2 if day == second else 0))
                prices = {symbol: closes[symbol] * sway for symbol in PRICED}
                meta = dict(loaded.meta)
                meta["day_plans"] = _day_plans(prices, day)
                meta["day_picks"] = ["UPCO", "DOWNCO", "NEWCO"]
                p = prices["UPCO"]  # a buy-now trend plan, so trend traders hold UPCO with no target
                meta["trend_plans"] = dict(meta["trend_plans"]) | {"UPCO": asdict(trend_plan(
                    "UPCO", "Uptrend", price=p, ma50=p * 0.995, ma200=p * 0.8, atr=p * 0.02, low_20d=p * 0.95))}
                bars = {symbol: _bar(bar_start, prices[symbol]) for symbol in WATCHLIST}
                market = MarketView(bars, prices, lambda symbol, d, c=closes: c.get(symbol))
                traders.run(conn, cycle, meta, market, personas)
            after = _pt(day, time(13, 5))
            traders.run(conn, after, dict(loaded.meta), MarketView({}, closes, lambda s, d, c=closes: c.get(s)),
                        personas)
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fill a new or empty folder with demo data for the page.")
    parser.add_argument("folder", type=Path, help="the folder to fill, e.g. one in a scratch area")
    folder = parser.parse_args(argv).folder.resolve()
    build(folder)
    print(f"Demo home ready in {folder}. Serve it with {HOME_VARIABLE} set to that folder: python server.py --no-loop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
