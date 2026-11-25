"""The JSON payloads behind the page (addendum A4, A5): dashboard, ticker detail, news and accounts."""

import json
import math
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from tests import fakes
from tests.fakes import FAKE_NOW, make_home_snapshot
from tracker.accounts import connect, ensure_started, record_equity, set_note, start_at_close
from tracker.config import paths
from tracker.dashboard import accounts_payload, chart_time, dashboard, news, ticker_detail
from tracker.market import ET, PT
from tracker.research import LOCK_FILE, STATUS_FILE
from tracker.rules_account import TREND_SKIPPED_NOTE
from tracker.snapshot import write_fetch_status

TICKERS = {"UPCO", "DOWNCO", "NEWCO", "LEVX"}
DASHBOARD_KEYS = {
    "now", "fetched_at", "session", "session_date", "status_line", "banner",
    "mood", "trend", "trend_picks", "best_picks", "on_deck", "day", "day_picks", "most_in_play", "day_badges",
    "trend_plans", "day_plans", "dip", "dip_picks", "dip_plans", "dip_panel", "volatility", "errors",
    "tickers", "sparks", "events", "event_errors", "analysis", "research", "fetch", "accounts",
    "config_error", "accounts_error", "poll_seconds",
}
DETAIL_KEYS = {
    "symbol", "name", "kind", "tracks", "trend", "day", "trend_plan", "day_plan", "badge",
    "daily", "intraday", "levels", "best_breakdown", "trend_breakdown", "day_breakdown", "headlines", "catalysts", "notes",
    "dip", "dip_plan", "dip_breakdown", "volatility", "discount_plan", "plan_choice", "short_plan", "day_short_plan",
}
UPCO_NOTES = """## Big picture

Markets were calm.

## Ticker notes

### UPCO

**Case for** The raised forecast.

**Key headlines**
- [Analysts weigh in on Upco](https://example.com/UPCO/2)

## Day-trade notes for today

### UPCO

Quiet before the open.
"""


@pytest.fixture
def snap(home):
    """The home with a snapshot of the fakes taken at FAKE_NOW (5:45 AM PT, pre-market)."""
    assert make_home_snapshot(home, FAKE_NOW)
    return home


def pt(h, m, day=19):
    return datetime(2026, 11, day, h, m, tzinfo=PT)


def strict(payload):
    """The payload as the page receives it: strict JSON, no NaN or infinity."""
    return json.loads(json.dumps(payload, allow_nan=False))


def edit_meta(home, change):
    """Change the saved snapshot's meta in place (as written by save_snapshot, NaN allowed)."""
    path = home / "data" / "snapshot.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    change(meta)
    path.write_text(json.dumps(meta), encoding="utf-8")


def set_mtime(path, moment):
    os.utime(path, (moment.timestamp(), moment.timestamp()))


# --- Dashboard --------------------------------------------------------------------


def test_dashboard_before_any_data(home):
    payload = dashboard(FAKE_NOW)
    assert payload["banner"] == "No data yet."
    assert payload["status_line"] == "No data yet · Pre-market · Thu Nov 19"
    assert payload["trend"] == [] and payload["sparks"] == {} and payload["accounts"] == []
    assert payload["analysis"]["exists"] is False and payload["analysis"]["markdown"] is None
    assert payload["mood"] is None and payload["config_error"] is None
    strict(payload)
    # The other payloads never raise for missing files either.
    detail = ticker_detail("UPCO", FAKE_NOW)
    assert detail["daily"] == [] and detail["intraday"] == [] and detail["trend"] is None
    assert news(None, FAKE_NOW)["rows"] == []
    assert accounts_payload(FAKE_NOW)["accounts"] == []


def test_dashboard_has_everything_the_overview_needs(snap):
    payload = dashboard(FAKE_NOW)
    assert DASHBOARD_KEYS <= set(payload)
    assert set(payload["tickers"]) == TICKERS
    assert payload["tickers"]["LEVX"] == {"name": "Levx Ultra Silver", "kind": "leveraged", "tracks": "2× silver"}
    spark = payload["sparks"]["UPCO"]
    assert len(spark["daily"]) == 126 and all(len(row) == 4 for row in spark["daily"])
    assert spark["daily"][-1][0] == "2026-11-18"
    # Today's pre-market so far (4:00 to 8:40 AM ET), against Wednesday's close.
    assert len(spark["intraday"]) == 57
    assert spark["intraday"][0][0] == chart_time(datetime(2026, 11, 19, 4, 0, tzinfo=ET))
    assert spark["prev_close"] == pytest.approx(spark["daily"][-1][1])
    assert payload["status_line"] == "Data as of 5:45 AM PT · Pre-market · Thu Nov 19"
    assert payload["mood"]["mood"] == "Risk-on"
    assert payload["banner"] is None and payload["config_error"] is None
    assert (payload["session"], payload["session_date"], payload["poll_seconds"]) == ("pre", "2026-11-19", 60)
    assert payload["trend_picks"] == ["UPCO"] and payload["day_badges"]["LEVX"] == "In play"
    assert payload["events"][0] == {
        "day": "2026-11-24", "time_label": "", "title": "Upco Industries earnings", "kind": "earnings",
        "impact": "medium", "tickers": ["UPCO"], "confirmed": True, "estimated": False, "source": None,
    }
    assert payload["fetch"]["ok"] is True
    json.dumps(payload)
    strict(payload)


def test_dashboard_mood_carries_breadth_as_strict_json(snap):
    mood = strict(dashboard(FAKE_NOW))["mood"]
    assert mood["adjusted_by"] is None and mood["base_mood"] == "Risk-on"
    breadth = mood["breadth"]
    assert {"label", "points", "line", "reasons", "participation", "small_caps", "sectors", "vix_trend", "term"} <= set(
        breadth
    )
    assert breadth["label"] == "Healthy" and len(breadth["sectors"]["rows"]) == 11 and len(breadth["reasons"]) == 6
    assert breadth["sectors"]["leaders_today"] == ["XLK", "XLY"]


def test_dashboard_breadth_nan_becomes_null(snap):
    def nan_rel(meta):
        meta["mood"]["breadth"]["participation"]["rel"] = float("nan")
        meta["mood"]["adjusted_by"] = "narrow rally"

    edit_meta(snap, nan_rel)
    mood = strict(dashboard(FAKE_NOW))["mood"]
    assert mood["breadth"]["participation"]["rel"] is None and mood["adjusted_by"] == "narrow rally"


def test_banner_when_the_last_fetch_failed(home):
    assert make_home_snapshot(home, pt(8, 55))
    write_fetch_status(paths().data, False, "Yahoo didn't respond: timed out", pt(9, 5))
    assert dashboard(pt(9, 6))["banner"] == "Yahoo didn't respond at 9:05 AM. Showing data from 8:55 AM."
    # Any other failure shows its own message.
    write_fetch_status(paths().data, False, "Refresh failed (KeyError: 'x'); see logs/fetch.log", pt(9, 5))
    assert dashboard(pt(9, 6))["banner"] == (
        "Refresh failed (KeyError: 'x'); see logs/fetch.log. Tried at 9:05 AM. Showing data from 8:55 AM."
    )


def test_banner_when_data_is_old_in_session(snap):
    assert dashboard(FAKE_NOW + timedelta(minutes=20))["banner"] == "Data is 20 minutes old."
    assert dashboard(FAKE_NOW + timedelta(minutes=10))["banner"] is None
    saturday = pt(10, 0, day=21)
    payload = dashboard(saturday)
    assert payload["banner"] is None
    assert payload["status_line"] == "Data as of Thu Nov 19, 5:45 AM PT · Closed · Sat Nov 21"


def test_dashboard_with_a_broken_watchlist(snap):
    (snap / "watchlist.toml").write_text("not toml [", encoding="utf-8")
    payload = dashboard(FAKE_NOW)
    assert payload["config_error"].startswith("cannot read")
    assert [row["symbol"] for row in payload["trend"]] == ["UPCO", "DOWNCO", "NEWCO", "LEVX"]
    assert payload["tickers"] == {} and set(payload["sparks"]) == TICKERS
    strict(payload)


def test_analysis_leaves_out_ticker_notes_and_flags_stale(snap):
    analysis = snap / "analysis.md"
    analysis.write_text(UPCO_NOTES, encoding="utf-8")
    set_mtime(analysis, FAKE_NOW - timedelta(hours=25))
    shown = dashboard(FAKE_NOW)["analysis"]
    assert shown["exists"] is True and shown["stale"] is True
    assert "Markets were calm." in shown["markdown"] and "## Day-trade notes for today" in shown["markdown"]
    assert "## Ticker notes" not in shown["markdown"] and "Case for" not in shown["markdown"]
    assert datetime.fromisoformat(shown["updated_at"]) == FAKE_NOW - timedelta(hours=25)

    set_mtime(analysis, FAKE_NOW - timedelta(hours=1))
    assert dashboard(FAKE_NOW)["analysis"]["stale"] is False
    # A finished run's time counts over the file's own.
    finished = FAKE_NOW - timedelta(minutes=30)
    status = {"state": "done", "finished_at": finished.isoformat()}
    (snap / "data" / STATUS_FILE).write_text(json.dumps(status), encoding="utf-8")
    assert datetime.fromisoformat(dashboard(FAKE_NOW)["analysis"]["updated_at"]) == finished


def test_research_status_includes_is_running(snap):
    assert dashboard(FAKE_NOW)["research"]["is_running"] is False
    lock = snap / "data" / LOCK_FILE
    lock.write_text(FAKE_NOW.isoformat(), encoding="utf-8")
    set_mtime(lock, FAKE_NOW)
    shown = dashboard(FAKE_NOW)["research"]
    assert shown["is_running"] is True
    assert shown["state"] is None and shown["orders"]["dropped"] == []


# --- Ticker detail ----------------------------------------------------------------


def test_ticker_detail_for_a_ranked_stock(snap):
    detail = ticker_detail("UPCO", FAKE_NOW)
    assert set(detail) == DETAIL_KEYS
    assert (detail["name"], detail["kind"], detail["tracks"]) == ("Upco Industries", "stock", "")
    trend = detail["trend"]
    assert len(detail["daily"]) == 126 and detail["daily"][-1]["ma200"] is not None
    # The chart's averages, over the full history, end on the score's own.
    assert detail["daily"][-1]["ma50"] == pytest.approx(trend["ma50"])
    assert detail["daily"][-1]["ma200"] == pytest.approx(trend["ma200"])
    assert detail["daily"][-1]["close"] == pytest.approx(trend["price"])

    breakdown = detail["trend_breakdown"]
    points = [check["points"] for check in breakdown["checks"]]
    assert points[:3] == [25, 25, 25] and 0 <= points[3] <= 25
    assert [check["label"] for check in breakdown["checks"]] == [
        "Price above the 50-day", "Price above the 200-day", "50-day above the 200-day", "Distance above the 200-day",
    ]
    assert all(check["ok"] == (check["points"] == check["of"]) for check in breakdown["checks"])
    assert breakdown["formula"].endswith(f"= {round(trend['total'])}")
    assert breakdown["formula"] == "0.35 × 100 + 0.30 × 100 + 0.15 × 100 + 0.20 × 50 = 90"
    assert breakdown["momentum"] == {"ret_3m": trend["ret_3m"], "ret_6m": trend["ret_6m"], "rank": 1, "of": 2}
    assert breakdown["strength"] == {
        "stock": trend["avg_return"], "nasdaq": trend["bench_avg"], "gap": trend["excess"], "points": 100.0,
    }
    assert breakdown["sentiment"] == {"count": 2, "word": "little news", "points": 50.0}
    assert breakdown["need"] == {"pct": pytest.approx(trend["ma200"] / trend["price"] - 1), "ma200": trend["ma200"]}

    assert detail["trend_plan"]["kind"] == "buy_zone"
    assert detail["headlines"] and all("Upco" in h["title"] for h in detail["headlines"])
    assert detail["notes"] == {"trend": None, "day": None}
    strict(detail)


def test_ticker_detail_best_breakdown(snap):
    detail = ticker_detail("DOWNCO", FAKE_NOW)
    best = detail["best_breakdown"]
    assert best["total"] == detail["trend"]["best"]["total"] and best["note"] == ""
    keys = [c["key"] for c in best["components"]]
    assert keys == ["trend", "value", "quality", "analysts", "resilience", "news"]
    value = best["components"][1]
    assert value["weight"] == 0.25 and value["share"] == 0.25 and value["reasons"][0].startswith("Forward P/E 11.8")
    assert best["formula"].startswith("0.25 × ") and best["formula"].endswith(f"= {round(best['total'])}")
    assert len(best["top"]) == 2
    payload = dashboard(FAKE_NOW)
    assert set(payload["best_picks"]) == {"UPCO", "DOWNCO"}
    assert all("best" in r for r in payload["trend"])
    json.dumps(payload, allow_nan=False)
    assert ticker_detail("LEVX", FAKE_NOW)["best_breakdown"] is None
    assert ticker_detail("NEWCO", FAKE_NOW)["best_breakdown"] is None


def test_ticker_detail_for_a_leveraged_fund(snap):
    detail = ticker_detail("LEVX", FAKE_NOW)
    assert detail["trend_plan"] is None and detail["trend_breakdown"] is None
    day = detail["day_breakdown"]
    assert "resets daily" in day["why"]
    assert day["why"] == (
        "LEVX is up 4.0% on 3.0× its usual volume. It typically moves 2.0% a day, and fresh news names it. "
        "It is a 2× silver fund that resets daily, so it is for same-day trades only."
    )
    assert day["points"]["move"]["of"] == 35
    assert {part: points["of"] for part, points in day["points"].items()} == {
        "move": 35, "volume": 30, "range": 20, "catalyst": 15,
    }
    assert sum(points["got"] for points in day["points"].values()) == pytest.approx(detail["day"]["score"])
    assert (day["gate"]["move_ok"], day["gate"]["volume_ok"], day["gate"]["passes"]) == (True, True, True)
    assert detail["badge"] == "In play" and detail["day_plan"]["stale"] is False

    # The plan session's bars (Wednesday's, 4:00 AM to 8:00 PM ET), with VWAP from the open on.
    bars = detail["intraday"]
    assert len(bars) == 192
    assert bars[0]["t"] == chart_time(datetime(2026, 11, 18, 4, 0, tzinfo=ET))
    assert bars[65]["vwap"] is None and bars[66]["vwap"] is not None  # 9:25 and 9:30 AM ET
    levels = detail["levels"]
    assert bars[-1]["vwap"] == pytest.approx(levels["vwap"])
    assert levels["open"] == pytest.approx(bars[66]["open"]) and levels["last"] == pytest.approx(bars[-1]["close"])
    assert levels["high"] > levels["low"]
    assert levels["prev_close"] == pytest.approx(detail["daily"][-2]["close"])  # Tuesday's close
    assert detail["catalysts"] and all("silver" in h["title"] for h in detail["catalysts"])
    strict(detail)


def test_day_breakdown_shows_each_gate_test(snap):
    def heavy_volume_only(meta):
        row = next(row for row in meta["day"] if row["symbol"] == "UPCO")
        row |= {"rvol": 2.0, "passes_gate": True}

    edit_meta(snap, heavy_volume_only)
    gate = ticker_detail("UPCO", FAKE_NOW)["day_breakdown"]["gate"]
    assert (gate["move_ok"], gate["volume_ok"], gate["passes"]) == (False, True, True)
    assert gate["move_text"] == "Moved at least half its typical range: 0.0% vs 1.0% needed"
    assert gate["volume_text"] == "Volume at least 1.5× normal: 2.0×"
    assert gate["text"] == "Either one is enough, so it counts as in play today."
    quiet = ticker_detail("DOWNCO", FAKE_NOW)["day_breakdown"]
    assert quiet["gate"]["passes"] is False and quiet["why"].startswith("DOWNCO is flat on 1.0× its usual volume.")


def test_plan_that_failed_is_not_shown_as_a_skip(snap):
    def plan_raised(meta):  # what fetch saves when day_plan raises for a gate-passer
        del meta["day_plans"]["LEVX"]
        meta["day_badges"]["LEVX"] = "Skip"

    edit_meta(snap, plan_raised)
    assert dashboard(FAKE_NOW)["day_badges"]["LEVX"] == "No plan (error)"
    detail = ticker_detail("LEVX", FAKE_NOW)
    assert detail["badge"] == "No plan (error)" and detail["day_plan"] is None
    assert len(detail["intraday"]) == 57  # no plan session: the latest session's bars, Thursday's pre-market


def test_ticker_detail_notes_and_key_headlines(snap):
    (snap / "analysis.md").write_text(UPCO_NOTES, encoding="utf-8")
    detail = ticker_detail("UPCO", FAKE_NOW)
    first, second = detail["headlines"]
    assert (first["url"], first["key"]) == ("https://example.com/UPCO/2", True)  # older, but key comes first
    assert second["key"] is False
    assert detail["notes"]["trend"].startswith("**Case for** The raised forecast.")
    assert detail["notes"]["day"] == "Quiet before the open."


def test_ticker_detail_unknown_symbol_is_none(snap):
    assert ticker_detail("ZZZZ", FAKE_NOW) is None
    assert ticker_detail("SPY", FAKE_NOW) is None  # a benchmark: prices on disk, but neither listed nor held


def test_ticker_detail_for_a_held_symbol_off_the_watchlist(snap):
    conn = connect()
    try:
        assert ensure_started(conn, FAKE_NOW)
        with conn:
            conn.execute(
                "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, stop, initial_stop, "
                "status) VALUES ('rules', 'SPY', 'trend', 10, 130.0, ?, 120.0, 120.0, 'open')",
                (FAKE_NOW.isoformat(),),
            )
    finally:
        conn.close()
    detail = ticker_detail("SPY", FAKE_NOW)
    assert (detail["symbol"], detail["name"], detail["kind"]) == ("SPY", "SPY", None)
    assert len(detail["daily"]) == 126 and detail["intraday"]
    assert detail["trend"] is None and detail["headlines"] == [] and detail["day_breakdown"] is None
    strict(detail)


# --- Dip buys (A21) ---------------------------------------------------------------

DIPCO_LINE = "Dip buy above $81.52 · stop $77.44 · target $90.15"


def test_dashboard_dip_panel(home):
    fakes.add_dipco(home)
    assert make_home_snapshot(home, FAKE_NOW)
    d = dashboard(FAKE_NOW)
    assert d["dip_picks"] == ["DIPCO"] and set(d["dip_plans"]) == {"DIPCO"} and len(d["dip"]) == 3
    assert d["dip_panel"] == [{
        "symbol": "DIPCO", "name": "Dipco Devices", "price": pytest.approx(80.6352, abs=1e-3), "move": 0.0,
        "score": pytest.approx(71.155, abs=1e-3), "reason": "-12% in 5 days · RSI 10 · -24% vs 50-day · -11% vs 200-day · bounced",
        "tag": "against the trend", "line": DIPCO_LINE, "status": "ok", "for_next_session": True,
    }]
    strict(d)


def test_dashboard_without_dips(snap):
    d = dashboard(FAKE_NOW)
    assert d["dip_panel"] == [] and d["dip_picks"] == [] and d["dip_plans"] == {} and len(d["dip"]) == 2

    def old_snapshot(meta):
        for key in ("dip", "dip_picks", "dip_plans"):
            del meta[key]

    edit_meta(snap, old_snapshot)
    d = dashboard(FAKE_NOW)
    assert (d["dip"], d["dip_picks"], d["dip_plans"], d["dip_panel"]) == ([], [], {}, [])
    detail = ticker_detail("UPCO", FAKE_NOW)
    assert (detail["dip"], detail["dip_plan"], detail["dip_breakdown"]) == (None, None, None)


def test_ticker_detail_dip_breakdown(home):
    fakes.add_dipco(home)
    assert make_home_snapshot(home, FAKE_NOW)
    dipco = ticker_detail("DIPCO", FAKE_NOW)
    breakdown = dipco["dip_breakdown"]
    assert breakdown["formula"] == "40 + 8.7 + 7.5 + 15 = 71"
    assert [p["label"] for p in breakdown["points"]] == ["Drop or oversold depth", "Long-term strength", "News tone", "Bounce"]
    assert [p["of"] for p in breakdown["points"]] == [40, 30, 15, 15]
    assert sum(p["got"] for p in breakdown["points"]) == pytest.approx(dipco["dip"]["score"])
    assert [c["ok"] for c in breakdown["checks"]] == [True] * 4
    assert (breakdown["qualifies"], breakdown["tag"]) == (True, "against the trend")
    assert breakdown["reason"] == dipco["dip"]["reason"]
    assert dipco["dip_plan"]["line"] == DIPCO_LINE
    strict(dipco)

    upco = ticker_detail("UPCO", FAKE_NOW)
    assert upco["dip_breakdown"]["qualifies"] is False and upco["dip_breakdown"]["checks"][0]["ok"] is False
    assert upco["dip_breakdown"]["tag"] == "" and upco["dip_plan"] is None
    levx = ticker_detail("LEVX", FAKE_NOW)
    assert (levx["dip"], levx["dip_plan"], levx["dip_breakdown"]) == (None, None, None)


def test_chart_time_is_pt_wall_clock():
    assert chart_time(datetime(2026, 11, 19, 9, 30, tzinfo=ET)) == int(
        datetime(2026, 11, 19, 6, 30, tzinfo=timezone.utc).timestamp()
    )
    assert chart_time(datetime(2026, 7, 1, 9, 30, tzinfo=ET)) == int(  # daylight saving time
        datetime(2026, 7, 1, 6, 30, tzinfo=timezone.utc).timestamp()
    )


# --- News -------------------------------------------------------------------------


def test_news_all_and_by_symbol(snap):
    every = news(None, FAKE_NOW)
    assert every["symbol"] is None
    assert every["rows"] and all("tickers" in row for row in every["rows"])
    assert set(every["counts"]) == TICKERS
    one = news("UPCO", FAKE_NOW)
    assert one["symbol"] == "UPCO"
    assert one["rows"] and all(row["tickers"] == ["UPCO"] for row in one["rows"])
    assert one["counts"] == every["counts"] and one["counts"]["UPCO"] == len(one["rows"])
    assert news("ZZZZ", FAKE_NOW)["rows"] == []


def test_payload_drops_non_http_links(snap):
    hostile = {
        "title": "Upco <img src=x onerror=alert(1)>",
        "source": "Bad Feed",
        "url": "javascript:alert(1)",
        "published": (FAKE_NOW - timedelta(minutes=30)).astimezone(timezone.utc).isoformat(),
        "compound": 0.0,
    }
    edit_meta(snap, lambda meta: meta["headlines"]["UPCO"].append(hostile))
    for rows in (
        ticker_detail("UPCO", FAKE_NOW)["headlines"],
        news(None, FAKE_NOW)["rows"],
        news("UPCO", FAKE_NOW)["rows"],
    ):
        [shown] = [row for row in rows if row["source"] == "Bad Feed"]
        assert shown["url"] == "" and shown["title"] == hostile["title"]  # the title stays text for the page


def test_payloads_are_strict_json_when_the_snapshot_holds_nan(snap):
    def not_finite(meta):
        upco = next(row for row in meta["trend"] if row["symbol"] == "UPCO")
        upco |= {"atr": math.nan, "low_20d": math.inf}
        next(row for row in meta["day"] if row["symbol"] == "LEVX")["atr"] = math.nan

    edit_meta(snap, not_finite)
    payload = strict(dashboard(FAKE_NOW))
    upco = next(row for row in payload["trend"] if row["symbol"] == "UPCO")
    assert upco["atr"] is None and upco["low_20d"] is None
    assert strict(ticker_detail("UPCO", FAKE_NOW))["trend"]["atr"] is None
    assert strict(ticker_detail("LEVX", FAKE_NOW))["day"]["atr"] is None
    strict(news(None, FAKE_NOW))
    newco = payload["sparks"]["NEWCO"]["daily"]  # 30 days of history: no averages yet
    assert newco[-1][2] is None and newco[-1][3] is None


# --- Accounts ---------------------------------------------------------------------


def test_each_tickers_volatility_reaches_the_page(snap):
    payload = dashboard(FAKE_NOW)
    vol = payload["volatility"]
    assert vol and all(v["label"] in {"Low", "Normal", "High", "Extreme"} for v in vol.values())
    symbol = next(iter(vol))
    assert ticker_detail(symbol, FAKE_NOW)["volatility"] == vol[symbol]
    edit_meta(snap, lambda meta: meta.pop("volatility"))  # a snapshot from before volatility existed
    assert dashboard(FAKE_NOW)["volatility"] == {} and ticker_detail(symbol, FAKE_NOW)["volatility"] is None


def test_accounts_payload_before_and_after_start(snap):
    before = accounts_payload(FAKE_NOW)
    assert before["started_on"] is None and before["accounts"] == [] and before["equity"] == []
    assert before["note"] == "The simulation only trades while this PC is on and the server is running."
    assert before["trend_skipped"] is None

    overflow = {"entry": None, "reason": "4,957 more entries dropped: too many entries"}
    status = {"orders": {"state": "applied", "message": "1 order accepted, 4,957 dropped", "accepted": 1,
                         "dropped": [overflow]}}
    (snap / "data" / STATUS_FILE).write_text(json.dumps(status), encoding="utf-8")
    conn = connect()
    try:
        assert ensure_started(conn, FAKE_NOW)
        record_equity(conn, FAKE_NOW, {"QQQ": 100.0})
        set_note(conn, TREND_SKIPPED_NOTE, "")  # cleared: no skip to show
    finally:
        conn.close()

    after = accounts_payload(FAKE_NOW)
    assert after["started_on"] == "2026-11-19"
    assert [account["name"] for account in after["accounts"]] == ["rules", "claude"]
    assert after["accounts"][0]["started_on"] == "2026-11-19"
    assert len(after["equity"]) == 1
    assert after["research_orders"]["dropped"] == [overflow]
    assert after["trend_skipped"] is None
    heat = after["accounts"][0]["heat"]
    assert (heat["fraction"], heat["open"], heat["pending"], heat["cap_fraction"]) == (0.0, 0.0, 0.0, 0.30)
    strict(after)

    summary = dashboard(FAKE_NOW)["accounts"]
    assert [set(account) for account in summary] == [{"name", "label", "equity", "cash", "total_return", "vs_qqq", "today"}] * 2
    assert summary[0]["equity"] == 100_000.0


def test_accounts_carry_todays_change_worked_out_by_the_server(snap):
    conn = connect()
    try:
        start_at_close(conn, date(2026, 11, 19), 500.0)
        record_equity(conn, datetime(2026, 11, 20, 9, 35, tzinfo=ET), {"QQQ": 505.0})
        conn.execute("UPDATE accounts SET cash = 101240.15 WHERE name = 'rules'")
        conn.execute("UPDATE accounts SET cash = 99690 WHERE name = 'claude'")
        conn.commit()
    finally:
        conn.close()

    now = datetime(2026, 11, 20, 9, 40, tzinfo=ET)
    accounts = {a["name"]: a for a in strict(accounts_payload(now))["accounts"]}
    rules, claude = accounts["rules"]["today"], accounts["claude"]["today"]
    assert rules == {"change": pytest.approx(1_240.15), "pct": pytest.approx(0.0124015), "session": "2026-11-20",
                     "is_today": True, "label": "today"}
    assert claude["change"] == pytest.approx(-310.0) and claude["pct"] == pytest.approx(-0.0031)
    summary = {a["name"]: a for a in strict(dashboard(now))["accounts"]}
    assert summary["rules"]["today"] == rules and summary["claude"]["today"] == claude

    saturday = strict(accounts_payload(datetime(2026, 11, 21, 12, 0, tzinfo=ET)))["accounts"][0]["today"]
    assert saturday["label"] == "Fri" and saturday["is_today"] is False
    assert saturday["change"] == 0.0  # Friday's close point matches the start: the live cash change came later

    before = strict(accounts_payload(datetime(2026, 11, 20, 6, 0, tzinfo=ET)))["accounts"][0]["today"]
    assert before["label"] == "Thu" and before["change"] == 0.0  # the start day: the start point both ends


def test_a_broken_accounts_database_never_breaks_the_page(snap):
    (snap / "data" / "accounts.db").write_bytes(b"this is not a database" * 100)

    payload = dashboard(FAKE_NOW)
    assert payload["accounts"] == []
    assert payload["accounts_error"].startswith("The accounts database can't be read: ")
    assert payload["trend"]  # the rest of the page still loads
    strict(payload)

    accounts = accounts_payload(FAKE_NOW)
    assert accounts["accounts"] == [] and accounts["equity"] == [] and accounts["started_on"] is None
    assert accounts["error"] == payload["accounts_error"]
    assert accounts["note"] == "The simulation only trades while this PC is on and the server is running."
    strict(accounts)


def test_a_broken_accounts_database_never_breaks_a_ticker_detail(snap):
    (snap / "data" / "accounts.db").write_bytes(b"this is not a database" * 100)

    detail = ticker_detail("UPCO", FAKE_NOW)
    assert detail is not None and detail["symbol"] == "UPCO"
    strict(detail)
    assert ticker_detail("SPY", FAKE_NOW) is None  # held symbols can't be read, so only listed ones open


def test_accounts_error_is_none_when_the_database_is_fine(snap):
    assert dashboard(FAKE_NOW)["accounts_error"] is None
    assert accounts_payload(FAKE_NOW)["error"] is None


# --- Your position (tracker.mysize) --------------------------------------------------------------------------------


def test_detail_plans_carry_a_hint_until_the_account_size_is_set(snap):
    detail = ticker_detail("UPCO", FAKE_NOW)
    plan = detail["trend_plan"]
    assert plan["status"] == "ok" and plan["mine"] == {"hint": "Set your account size in Settings to see shares"}
    assert set(detail) == DETAIL_KEYS
    strict(detail)


def test_detail_plans_carry_your_position_once_the_account_size_is_set(snap):
    from tracker import mysize, settings

    settings.save({"account_size": 140000})
    edit_meta(snap, lambda meta: meta.update(mood={"mood": "Risk-off"}))
    detail = ticker_detail("UPCO", FAKE_NOW)
    plan = detail["trend_plan"]
    mine = plan["mine"]
    assert mine["shares"] > 0 and mine["notes"][0] == "scaled 0.4× for Risk-off"
    expected = mysize.position({k: v for k, v in plan.items() if k != "mine"}, settings.sizing(),
                               scale=(0.4, ["0.4× for Risk-off"]), stats=mysize.load_stats())
    assert mine == strict(expected)
    assert mine["expected"]["type"] == "trend"
    strict(detail)
    settings.save({"scale_for_market": False})
    assert ticker_detail("UPCO", FAKE_NOW)["trend_plan"]["mine"]["shares"] > mine["shares"]


def test_the_settings_payload_carries_the_sizing(home):
    from tracker import settings
    from tracker.dashboard import settings_payload

    body = settings_payload()
    assert {k: body[k] for k in settings.SIZING_DEFAULTS} == settings.SIZING_DEFAULTS
    settings.save({"account_size": 25000, "max_per_stock_pct": 20})
    body = settings_payload()
    assert body["account_size"] == 25000 and body["max_per_stock_pct"] == 20
