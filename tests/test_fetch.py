import json
import logging
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from functools import partial

import pandas as pd
import pytest

from tests import fakes
from tests.fakes import fake_download, fake_earnings, fake_headlines, make_home_snapshot
from tracker import fetch
from tracker.config import BREADTH_SYMBOLS, load_settings, paths
from tracker.fetch import FetchError, build_snapshot, main, refresh, split_daily, split_intraday
from tracker.market import PT
from tracker.plans import Plan
from tracker.snapshot import Loaded, load_snapshot, read_fetch_status

NOW = datetime(2026, 11, 19, 5, 45, tzinfo=PT)  # pre-market Thursday
IN_SESSION = datetime(2026, 11, 19, 7, 0, tzinfo=PT)  # 10:00 AM ET; the fakes' bars for today stop at 8:45 AM ET
NOW_UTC = NOW.astimezone(timezone.utc).isoformat()
DOWNLOAD = partial(fake_download, today=NOW.date())
SYMBOLS = ["UPCO", "DOWNCO", "NEWCO", "LEVX"]


class Recorder:
    """Wraps a fetcher and remembers what it was asked for."""

    def __init__(self, fetcher):
        self.fetcher = fetcher
        self.calls = []

    def __call__(self, arg):
        self.calls.append(arg)
        return self.fetcher(arg)


def failing_download(symbols, period, interval, prepost):
    raise ConnectionError("network down")


def empty_download(symbols, period, interval, prepost):
    return pd.DataFrame()


def old_headlines(t):
    return [replace(h, published=h.published - timedelta(days=5)) for h in fake_headlines(t)]


def build(previous=None, now=NOW, **overrides):
    deps = {"download": DOWNLOAD, "headlines_for": fake_headlines, "earnings_for": fake_earnings} | overrides
    return build_snapshot(load_settings(), now, previous, **deps)


def previous_with(**meta_changes) -> Loaded:
    meta, daily, intraday = build()
    return Loaded(meta | meta_changes, daily, intraday)


def minutes_ago(minutes: int) -> str:
    return (NOW - timedelta(minutes=minutes)).astimezone(timezone.utc).isoformat()


def test_build_snapshot_statuses(home):
    meta, d, i = build_snapshot(
        load_settings(), NOW, None, download=DOWNLOAD, headlines_for=fake_headlines, earnings_for=fake_earnings
    )
    st = {r["symbol"]: r["status"] for r in meta["trend"]}
    assert st == {"UPCO": "ranked", "DOWNCO": "ranked", "NEWCO": "too_new", "LEVX": "leveraged"}
    assert meta["trend_picks"] == ["UPCO"] and meta["session"] == "pre" and meta["session_date"] == "2026-11-19"
    assert "LEVX" in meta["most_in_play"]
    assert all(r["reason"] for r in meta["trend"] + meta["day"])
    assert meta["errors"] == []


def test_build_snapshot_meta_is_json_and_frames_are_long(home):
    meta, daily, intraday = build()

    assert json.loads(json.dumps(meta, allow_nan=False)) == meta
    assert meta["fetched_at"] == meta["daily_fetched_at"] == meta["news_fetched_at"] == NOW_UTC
    assert meta["earnings_fetched_on"] == "2026-11-19"
    assert meta["earnings"] == {"UPCO": ["2026-11-24"], "DOWNCO": ["2027-01-28"], "NEWCO": ["2027-02-04"]}
    assert set(meta["headlines"]) == set(SYMBOLS)
    assert meta["headlines"]["UPCO"][0]["published"] == minutes_ago(60)

    assert list(daily.columns) == ["symbol", "date", "open", "high", "low", "close", "adj_close", "volume"]
    assert list(intraday.columns) == ["symbol", "ts", "open", "high", "low", "close", "volume"]
    assert str(intraday["ts"].dt.tz) == "America/New_York"
    assert (daily["symbol"] == "NEWCO").sum() == 30
    assert daily["date"].max() == pd.Timestamp("2026-11-18")


def test_build_snapshot_uses_news_and_earnings_in_the_scores(home):
    meta, _, _ = build()
    trend = {r["symbol"]: r for r in meta["trend"]}
    day = {r["symbol"]: r for r in meta["day"]}
    assert trend["UPCO"]["flags"] == ["earnings in 5 days"]
    assert trend["UPCO"]["headline_count"] == 2
    assert all(r["catalyst"] for r in day.values())  # each has a headline naming it since yesterday's close
    assert day["LEVX"]["move"] == pytest.approx(0.04)
    assert day["LEVX"]["rvol"] == pytest.approx(3.0)

    meta, _, _ = build(headlines_for=old_headlines, earnings_for=lambda symbol: [])
    assert not any(r["catalyst"] for r in meta["day"])
    assert all(r["headline_count"] == 0 for r in meta["trend"])  # outside the 72-hour sentiment window

    meta, _, _ = build(headlines_for=old_headlines, earnings_for=lambda symbol: [date(2026, 11, 18)])
    day = {r["symbol"]: r for r in meta["day"]}
    assert day["UPCO"]["catalyst"]  # reported on the previous trading day
    assert not day["LEVX"]["catalyst"]  # earnings are looked up for stocks only
    assert all(r["flags"] == [] for r in meta["trend"])  # a past earnings date raises no flag


def test_headlines_that_do_not_name_the_ticker_are_not_a_catalyst(home):
    def market_news(t):
        return [replace(h, title="Stocks drift ahead of the open") for h in fake_headlines(t)]

    meta, _, _ = build(headlines_for=market_news, earnings_for=lambda symbol: [])
    assert not any(r["catalyst"] for r in meta["day"])
    assert all(r["headline_count"] == 2 for r in meta["trend"])


def test_missing_symbol_is_no_data(home):
    with open(home / "watchlist.toml", "a", encoding="utf-8") as f:
        f.write('\n[[ticker]]\nsymbol = "MISSING"\nname = "Missing Corp"\nkind = "stock"\n')

    meta, daily, intraday = build()

    assert {r["symbol"]: r["status"] for r in meta["trend"]}["MISSING"] == "no_data"
    assert {r["symbol"]: r["status"] for r in meta["day"]}["MISSING"] == "no_data"
    assert meta["errors"] and all("MISSING" in error for error in meta["errors"])
    assert "MISSING" not in set(daily["symbol"]) | set(intraday["symbol"])
    assert meta["trend_picks"] == ["UPCO"]


def test_benchmarks_are_fetched_but_not_scored(home):
    meta, daily, intraday = build()
    scored = {r["symbol"] for r in meta["trend"] + meta["day"]}
    assert {"SPY", "QQQ", "^VIX"} <= set(daily["symbol"]) and not scored & {"SPY", "QQQ", "^VIX"}


def test_extra_symbols_are_fetched_once(home):
    asked = []

    def download(symbols, period, interval, prepost):
        asked.append(list(symbols))
        return DOWNLOAD(symbols, period, interval, prepost)

    meta, _, _ = build(download=download, extra_symbols=["UPCO", "GONE"])

    both = [*SYMBOLS, "SPY", "QQQ", "^VIX", "GONE"]  # watchlist, benchmarks, held; each once
    assert asked == [both + list(BREADTH_SYMBOLS), both]  # the breadth symbols ride in the daily call only
    assert "GONE: no prices from Yahoo (held position)" in meta["errors"]


def test_breadth_symbols_are_fetched_but_never_scored(home):
    meta, daily, intraday = build()
    scored = {r["symbol"] for r in meta["trend"] + meta["day"] + meta["dip"]}
    assert set(BREADTH_SYMBOLS) <= set(daily["symbol"]) and not scored & set(BREADTH_SYMBOLS)
    assert not set(BREADTH_SYMBOLS) & set(intraday["symbol"])
    breadth = meta["mood"]["breadth"]
    assert breadth["label"] == "Healthy" and breadth["points"] == 3  # the fakes: broad, 7/11 sectors, VIX flat
    assert breadth["line"] == "Breadth: Healthy · Broad · 7/11 sectors > 50-day · VIX flat · term normal"
    assert meta["mood"]["adjusted_by"] is None and meta["mood"]["base_mood"] == "Risk-on"


def test_missing_breadth_symbols_are_na_never_an_error(home):
    meta, _, _ = build(download=partial(fake_download, today=NOW.date(), omit=set(BREADTH_SYMBOLS)))
    assert meta["errors"] == [] and meta["mood"]["mood"] == "Risk-on"
    breadth = meta["mood"]["breadth"]
    assert breadth["label"] == "Unknown" and breadth["participation"]["rel"] is None
    assert breadth["line"] == "Breadth: n/a · participation n/a · sectors n/a · VIX flat · term n/a"
    json.dumps(meta, allow_nan=False)


def test_a_failing_breadth_symbol_never_fails_the_refresh(home):
    omit = {"RSP", "XLK", "^VIX3M"}
    meta, _, _ = build(download=partial(fake_download, today=NOW.date(), omit=omit))
    breadth = meta["mood"]["breadth"]
    assert breadth["sectors"]["total"] == 10 and breadth["term"]["label"] is None
    assert "XLK" not in breadth["sectors"]["leaders_20d"] and meta["errors"] == []


def test_held_symbol_off_the_watchlist_is_saved_not_scored(home):
    settings = load_settings()
    settings = replace(settings, tickers=tuple(t for t in settings.tickers if t.symbol != "NEWCO"))

    meta, daily, intraday = build_snapshot(
        settings,
        NOW,
        None,
        extra_symbols=["NEWCO"],
        download=DOWNLOAD,
        headlines_for=fake_headlines,
        earnings_for=fake_earnings,
    )

    assert "NEWCO" in set(daily["symbol"]) and "NEWCO" in set(intraday["symbol"])
    assert "NEWCO" not in {r["symbol"] for r in meta["trend"] + meta["day"]} | set(meta["headlines"])
    assert meta["errors"] == []


def test_missing_benchmark_is_an_error_not_a_failure(home):
    meta, _, _ = build(download=partial(fake_download, today=NOW.date(), omit={"QQQ"}))
    assert "QQQ: no prices from Yahoo (benchmark)" in meta["errors"]
    assert meta["trend_picks"] == ["UPCO"]


@pytest.mark.parametrize(
    "missing_from, error",
    [("5m", "^VIX: no intraday prices from Yahoo (benchmark)"), ("1d", "^VIX: no daily prices from Yahoo (benchmark)")],
)
def test_benchmark_missing_one_series_says_which(home, missing_from, error):
    def download(symbols, period, interval, prepost):
        omit = {"^VIX"} if interval == missing_from else set()
        return fake_download(symbols, period, interval, prepost, today=NOW.date(), omit=omit)

    assert build(download=download)[0]["errors"] == [error]


def test_intraday_keeps_ohlc(home):
    assert list(build()[2].columns) == ["symbol", "ts", "open", "high", "low", "close", "volume"]


# --- Setups, plans and mood ----------------------------------------------------


def test_snapshot_carries_setups_plans_and_mood(home):
    meta, _, _ = build()
    trend = {r["symbol"]: r for r in meta["trend"]}
    assert trend["UPCO"]["setup"] == "Uptrend" and trend["DOWNCO"]["setup"] == "Downtrend" and trend["NEWCO"]["setup"] == ""
    assert trend["UPCO"]["strength"] > 50 and meta["mood"]["mood"] == "Risk-on"
    assert "beats Nasdaq by 23%" in trend["UPCO"]["reason"]  # QQQ's return is wired into the score
    assert meta["mood"]["line"] == (
        "Market: Risk-on · S&P above 50- & 200-day · Nasdaq above 50- & 200-day · VIX 15.0"
    )
    assert set(meta["trend_plans"]) == {"UPCO", "DOWNCO"} and meta["trend_plans"]["DOWNCO"]["status"] == "no_buy"
    assert set(meta["day_plans"]) == {"UPCO", "DOWNCO", "NEWCO", "LEVX"}
    assert meta["day_plans"]["LEVX"]["for_next_session"] is True  # FAKE_NOW is pre-market
    assert meta["day_plans"]["LEVX"]["stale"] is False  # yesterday's session is the latest that has opened
    assert meta["most_in_play"] == ["LEVX"] and meta["day_picks"] == []  # LEVX's breakout level is out of reach
    assert meta["day_badges"] == {"LEVX": "In play", "UPCO": "Quiet", "DOWNCO": "Quiet", "NEWCO": "Quiet"}
    assert meta["on_deck"] == [] and all(r["need"] is None for r in meta["trend"])
    json.dumps(meta, allow_nan=False)  # still plain JSON


def test_snapshot_survives_missing_benchmarks(home):
    meta, _, _ = build(download=partial(fake_download, today=NOW.date(), omit={"SPY", "QQQ", "^VIX"}))
    upco = {r["symbol"]: r for r in meta["trend"]}["UPCO"]
    assert meta["mood"]["mood"] == "Unknown" and meta["mood"]["line"] == "Market: no data"
    assert upco["strength"] == 50 and upco["excess"] is None and "Nasdaq" not in upco["reason"]
    assert meta["trend_picks"] == ["UPCO"]


def test_on_deck_rows_say_what_they_need(home, monkeypatch):
    real = fakes._daily_closes

    def near_the_200_day(symbol, days):
        if symbol != "DOWNCO":
            return real(symbol, days)
        closes = pd.Series(100.0, index=days)
        closes.iloc[-1] = 99.0  # just under its 200-day average of 99.995
        return closes

    monkeypatch.setattr(fakes, "_daily_closes", near_the_200_day)
    meta, _, _ = build()
    rows = {r["symbol"]: r for r in meta["trend"]}
    assert rows["DOWNCO"]["setup"] == "Near the 200-day" and meta["on_deck"] == ["DOWNCO"]
    assert rows["DOWNCO"]["need"] == pytest.approx({"pct": 99.995 / 99 - 1, "ma200": 99.995})
    assert rows["UPCO"]["need"] is None
    assert meta["trend_plans"]["DOWNCO"]["kind"] == "on_deck"


def test_day_plan_from_an_older_session_is_marked_stale(home):
    plans = build(now=IN_SESSION)[0]["day_plans"]  # today's session is open, but the bars stop before it
    assert plans["LEVX"]["inputs"]["session"] == "2026-11-18" and plans["LEVX"]["stale"] is True
    assert all(plan["stale"] for plan in plans.values())


def plan_at_the_price(session):
    """A day_plan stand-in whose buy level is the price itself, built from `session`'s bars."""

    def day_plan(symbol, intraday, daily, price, atr, now):
        return Plan(
            symbol, "day", "sideways", "ok", order="trigger", entry=price, stop=price - atr, target=price + 2 * atr,
            inputs={"session": session},
        )

    return day_plan


def test_stale_day_plan_is_never_a_pick(home, monkeypatch):
    monkeypatch.setattr(fetch, "day_plan", plan_at_the_price("2026-11-19"))
    meta, _, _ = build(now=IN_SESSION)
    assert meta["day_picks"] == ["LEVX"] and meta["day_badges"]["LEVX"] == "Pick"

    monkeypatch.setattr(fetch, "day_plan", plan_at_the_price("2026-11-18"))
    meta, _, _ = build(now=IN_SESSION)
    assert meta["day_plans"]["LEVX"]["stale"] is True
    assert meta["day_picks"] == [] and meta["day_badges"]["LEVX"] == "In play" and meta["most_in_play"] == ["LEVX"]


def test_day_plan_without_intraday_prices_is_no_plan(home):
    def download(symbols, period, interval, prepost):
        omit = {"UPCO"} if interval == "5m" else set()
        return fake_download(symbols, period, interval, prepost, today=NOW.date(), omit=omit)

    meta, _, _ = build(download=download)
    assert meta["day_plans"]["UPCO"]["status"] == "no_plan" and meta["day_plans"]["UPCO"]["stale"] is False
    assert meta["errors"] == ["UPCO: no intraday prices from Yahoo"]


def failing_for(symbol, real):
    def plan(name, *args, **kwargs):
        if name == symbol:
            raise ValueError("boom")
        return real(name, *args, **kwargs)

    return plan


def test_a_plan_that_fails_is_an_error_not_a_failure(home, monkeypatch, caplog):
    monkeypatch.setattr(fetch, "trend_plan", failing_for("DOWNCO", fetch.trend_plan))
    monkeypatch.setattr(fetch, "day_plan", failing_for("LEVX", fetch.day_plan))
    meta, _, _ = build()
    assert meta["errors"] == ["DOWNCO: no trade plan (ValueError: boom)", "LEVX: no trade plan (ValueError: boom)"]
    assert set(meta["trend_plans"]) == {"UPCO"} and set(meta["day_plans"]) == {"UPCO", "DOWNCO", "NEWCO"}
    assert meta["day_badges"]["LEVX"] == "Skip"
    assert "LEVX: no trade plan" in caplog.text and "ValueError: boom" in caplog.text  # logged with the traceback


def test_leveraged_funds_never_get_a_trend_plan(home, monkeypatch):
    real = fetch.score_trend

    def ranks_levx_too(*args, **kwargs):  # as if scoring ever ranked a leveraged fund
        results = real(*args, **kwargs)
        upco = next(r for r in results if r.symbol == "UPCO")
        return [replace(upco, symbol="LEVX") if r.symbol == "LEVX" else r for r in results]

    monkeypatch.setattr(fetch, "score_trend", ranks_levx_too)
    meta, _, _ = build()
    assert {r["symbol"]: r["status"] for r in meta["trend"]}["LEVX"] == "ranked"
    assert "LEVX" not in meta["trend_plans"]


# --- Dip buys (A21) --------------------------------------------------------------


def test_snapshot_carries_dip_rows(home):
    meta, _, _ = build()
    assert meta["dip_picks"] == [] and meta["dip_plans"] == {}
    rows = [(r["symbol"], r["qualifies"], r["tag"]) for r in meta["dip"]]
    assert rows == [("UPCO", False, ""), ("DOWNCO", False, "")]
    assert [r["score"] for r in meta["dip"]] == [pytest.approx(52.5), pytest.approx(47.5)]  # RSI 100 / RSI 0
    json.dumps(meta, allow_nan=False)


def test_dip_pick_in_the_snapshot(home):
    fakes.add_dipco(home)
    meta, _, _ = build()
    assert meta["dip_picks"] == ["DIPCO"]
    row = meta["dip"][0]
    assert (row["symbol"], row["qualifies"], row["tag"]) == ("DIPCO", True, "against the trend")
    assert row["score"] == pytest.approx(71.155, abs=0.001)
    assert row["points"] == pytest.approx({"oversold": 40, "long_term": 8.6554, "news": 7.5, "bounce": 15}, abs=0.001)
    trend = {r["symbol"]: r for r in meta["trend"]}["DIPCO"]
    assert trend["setup"] == "Breaking down" and trend["rsi"] == pytest.approx(9.7405, abs=0.001)
    plan = meta["dip_plans"]["DIPCO"]
    assert (plan["style"], plan["status"], plan["for_next_session"], plan["stale"]) == ("dip", "ok", True, False)
    assert plan["inputs"]["session"] == "2026-11-18"
    assert plan["entry"] == pytest.approx(81.5230, abs=0.001) and plan["stop"] == pytest.approx(77.4361, abs=0.001)
    # the rebound target: half the fall back up from the 10-day low to where the fall started (was the 20-day)
    assert plan["target"] == pytest.approx(90.1545, abs=0.001) and plan["inputs"]["drop_high"] > plan["target"]
    assert plan["line"] == "Dip buy above $81.52 · stop $77.44 · target $90.15"
    json.dumps(meta, allow_nan=False)


def test_dip_plan_in_session_uses_todays_bars(home):
    fakes.add_dipco(home)
    plan = build(now=IN_SESSION)[0]["dip_plans"]["DIPCO"]  # today's regular session has opened, but has no bars yet
    assert plan["inputs"]["session"] == "2026-11-18" and plan["stale"] is True and plan["for_next_session"] is True


def test_dip_plan_without_intraday_uses_the_latest_daily_bar(home):
    fakes.add_dipco(home)

    def download(symbols, period, interval, prepost):
        omit = {"DIPCO"} if interval == "5m" else set()
        return fake_download(symbols, period, interval, prepost, today=NOW.date(), omit=omit)

    meta, daily, _ = build(download=download)
    plan = meta["dip_plans"]["DIPCO"]
    high = daily[daily["symbol"] == "DIPCO"]["high"].iloc[-1]
    assert plan["inputs"]["session"] == "2026-11-18" and plan["stale"] is False
    assert plan["inputs"]["day_high"] == pytest.approx(high) and plan["entry"] == pytest.approx(81.5230, abs=0.001)


def test_dip_plan_without_a_10_day_low_is_no_plan(home, monkeypatch):
    fakes.add_dipco(home)
    real = fetch.score_trend

    def no_low_for_dipco(*args, **kwargs):
        return [replace(r, low_10d=None) if r.symbol == "DIPCO" else r for r in real(*args, **kwargs)]

    monkeypatch.setattr(fetch, "score_trend", no_low_for_dipco)
    meta, _, _ = build()
    plan = meta["dip_plans"]["DIPCO"]
    assert plan["status"] == "no_plan" and plan["inputs"]["low_10d"] is None and "10-day low" in plan["rule"]
    assert meta["errors"] == []
    json.dumps(meta, allow_nan=False)


def test_leveraged_funds_never_get_a_dip_reading(home, monkeypatch):
    fakes.add_dipco(home)
    real = fetch.score_trend

    def ranks_levx_as_dipco(*args, **kwargs):  # as if scoring ever ranked a leveraged fund
        results = real(*args, **kwargs)
        dipco = next(r for r in results if r.symbol == "DIPCO")
        return [replace(dipco, symbol="LEVX") if r.symbol == "LEVX" else r for r in results]

    monkeypatch.setattr(fetch, "score_trend", ranks_levx_as_dipco)
    meta, _, _ = build()
    assert "LEVX" not in [r["symbol"] for r in meta["dip"]] and meta["dip_picks"] == ["DIPCO"]


def test_a_dip_plan_that_raises_is_an_error_line(home, monkeypatch):
    fakes.add_dipco(home)

    def raising(*args, **kwargs):
        raise ValueError("bad")

    monkeypatch.setattr(fetch, "dip_plan", raising)
    meta, _, _ = build()
    assert meta["dip_picks"] == ["DIPCO"] and "DIPCO" not in meta["dip_plans"]
    assert "DIPCO: no trade plan (ValueError: bad)" in meta["errors"]


def test_build_snapshot_needs_an_aware_now(home):
    with pytest.raises(ValueError, match="timezone-aware"):
        build(now=NOW.replace(tzinfo=None))


def test_news_cached_for_30_minutes(home):
    def calls_with(previous, force=False):
        headlines_for = Recorder(fake_headlines)
        meta, _, _ = build(previous, force=force, headlines_for=headlines_for)
        return len(headlines_for.calls), meta

    fresh = previous_with(news_fetched_at=minutes_ago(10))
    calls, meta = calls_with(fresh)
    assert calls == 0
    assert meta["news_fetched_at"] == minutes_ago(10) and meta["headlines"] == fresh.meta["headlines"]
    assert all(r["catalyst"] for r in meta["day"])  # cached headlines still feed the scores

    calls, meta = calls_with(previous_with(news_fetched_at=minutes_ago(31)))
    assert calls == 4
    assert meta["news_fetched_at"] == NOW_UTC

    calls, meta = calls_with(fresh, force=True)
    assert calls == 4
    assert meta["news_fetched_at"] == NOW_UTC


def test_earnings_fetched_once_per_day(home):
    earnings_for = Recorder(fake_earnings)
    today = previous_with(earnings_fetched_on="2026-11-19")
    meta, _, _ = build(today, earnings_for=earnings_for)
    assert earnings_for.calls == []
    assert meta["earnings"] == today.meta["earnings"] and meta["earnings_fetched_on"] == "2026-11-19"
    assert {r["symbol"]: r["flags"] for r in meta["trend"]}["UPCO"] == ["earnings in 5 days"]

    meta, _, _ = build(previous_with(earnings_fetched_on="2026-11-18"), earnings_for=earnings_for)
    assert earnings_for.calls == ["UPCO", "DOWNCO", "NEWCO"]  # stocks only: LEVX is leveraged
    assert meta["earnings_fetched_on"] == "2026-11-19"


def test_refresh_failure_keeps_previous_and_records_status(home):
    data = paths().data
    fakes = {"headlines_for": fake_headlines, "earnings_for": fake_earnings}

    assert refresh(now=NOW, download=failing_download, **fakes) is False
    assert load_snapshot(data) is None
    status = read_fetch_status(data)
    assert status["message"].startswith("Yahoo didn't respond")
    assert status["ok"] is False and status["last_success"] is None

    assert make_home_snapshot(home, NOW) is True
    files = ("snapshot.json", "daily.parquet", "intraday.parquet")
    before = {name: (data / name).read_bytes() for name in files}
    good = read_fetch_status(data)
    assert good["ok"] is True and good["last_success"] == NOW_UTC

    later = NOW + timedelta(minutes=5)
    assert refresh(now=later, download=failing_download, **fakes) is False
    assert {name: (data / name).read_bytes() for name in files} == before
    status = read_fetch_status(data)
    assert status["ok"] is False
    assert status["last_success"] == good["last_success"]
    assert status["last_attempt"] == later.astimezone(timezone.utc).isoformat()
    assert status["message"].startswith("Yahoo didn't respond")


def test_benchmarks_alone_do_not_make_a_snapshot(home):
    benchmarks_only = partial(fake_download, today=NOW.date(), omit=set(SYMBOLS))
    with pytest.raises(FetchError, match="^Yahoo didn't respond"):
        build(download=benchmarks_only)

    assert make_home_snapshot(home, NOW) is True
    data = paths().data
    files = ("snapshot.json", "daily.parquet", "intraday.parquet")
    before = {name: (data / name).read_bytes() for name in files}

    later = NOW + timedelta(minutes=5)
    fakes = {"headlines_for": fake_headlines, "earnings_for": fake_earnings}
    assert refresh(now=later, download=benchmarks_only, **fakes) is False
    assert {name: (data / name).read_bytes() for name in files} == before
    status = read_fetch_status(data)
    assert status["ok"] is False and status["message"].startswith("Yahoo didn't respond")


def test_refresh_fails_when_yahoo_returns_nothing(home):
    assert refresh(now=NOW, download=empty_download, headlines_for=fake_headlines, earnings_for=fake_earnings) is False
    assert load_snapshot(paths().data) is None
    assert read_fetch_status(paths().data)["message"].startswith("Yahoo didn't respond")


def failing_headlines(t):
    raise KeyError("boom")


def test_refresh_failure_that_is_not_yahoo_says_so_and_logs_the_traceback(home):
    assert refresh(now=NOW, download=DOWNLOAD, headlines_for=failing_headlines, earnings_for=fake_earnings) is False

    assert load_snapshot(paths().data) is None
    status = read_fetch_status(paths().data)
    assert status["ok"] is False
    assert not status["message"].startswith("Yahoo didn't respond")
    assert status["message"] == "Refresh failed (KeyError: 'boom'); see logs/fetch.log"
    logged = (home / "logs" / "fetch.log").read_text(encoding="utf-8")
    assert "Traceback" in logged and "KeyError: 'boom'" in logged


def test_refresh_replaces_a_corrupt_previous_snapshot(home):
    assert make_home_snapshot(home, NOW) is True
    (paths().data / "snapshot.json").write_text("{not json", encoding="utf-8")

    later = NOW + timedelta(minutes=5)
    assert make_home_snapshot(home, later) is True

    loaded = load_snapshot(paths().data)
    assert loaded.meta["trend_picks"] == ["UPCO"]
    assert loaded.meta["fetched_at"] == later.astimezone(timezone.utc).isoformat()
    assert read_fetch_status(paths().data)["ok"] is True
    assert "previous snapshot is unreadable" in (home / "logs" / "fetch.log").read_text(encoding="utf-8")


def test_refresh_with_a_broken_watchlist_fails_without_raising(home):
    (home / "watchlist.toml").write_text("this is not toml [", encoding="utf-8")

    assert refresh(now=NOW, download=DOWNLOAD, headlines_for=fake_headlines, earnings_for=fake_earnings) is False

    status = read_fetch_status(paths().data)
    assert status["ok"] is False
    assert status["message"].startswith("Refresh failed (ConfigError:") and "logs/fetch.log" in status["message"]
    assert load_snapshot(paths().data) is None


def test_refresh_does_not_raise_when_the_status_cannot_be_written(home, monkeypatch):
    def locked(data_dir, ok, message, now):
        raise PermissionError("fetch_status.json is in use")

    monkeypatch.setattr("tracker.fetch.write_fetch_status", locked)
    fakes = {"headlines_for": fake_headlines, "earnings_for": fake_earnings}

    assert refresh(now=NOW, download=failing_download, **fakes) is False
    assert refresh(now=NOW, download=DOWNLOAD, **fakes) is True
    assert load_snapshot(paths().data) is not None
    assert "could not write the fetch status" in (home / "logs" / "fetch.log").read_text(encoding="utf-8")


def test_refresh_leaves_no_log_handlers_behind(home):
    assert make_home_snapshot(home, NOW) is True
    assert logging.getLogger("tracker").handlers == [] and logging.getLogger("yfinance").handlers == []


def test_refresh_saves_a_loadable_snapshot(home):
    assert make_home_snapshot(home, NOW) is True
    loaded = load_snapshot(paths().data)
    assert loaded.meta["trend_picks"] == ["UPCO"] and loaded.meta["session_date"] == "2026-11-19"
    assert len(loaded.daily_for("UPCO")) == 300
    assert len(loaded.intraday_for("LEVX")) == 10 * 192 + 57
    assert len(loaded.daily_for("QQQ")) == 300 and len(loaded.intraday_for("QQQ")) == 10 * 192 + 57


def test_main_skips_holiday(home):
    assert main([], now=datetime(2026, 11, 26, 6, 0, tzinfo=PT)) == 0
    assert not (home / "data" / "snapshot.json").exists()
    assert "not a trading day" in (home / "logs" / "fetch.log").read_text(encoding="utf-8")


def test_split_daily_meets_the_frame_contract():
    raw = fake_download(SYMBOLS + ["MISSING"], "2y", "1d", False, today=NOW.date())
    raw[("GHOST", "Close")] = float("nan")  # Yahoo returns all-NaN columns for a symbol it cannot price

    frames = split_daily(raw, SYMBOLS + ["MISSING", "GHOST"])

    assert set(frames) == set(SYMBOLS)
    for frame in frames.values():
        assert list(frame.columns) == ["open", "high", "low", "close", "adj_close", "volume"]
        assert frame.index.tz is None
    assert len(frames["UPCO"]) == 300 and len(frames["NEWCO"]) == 30


def test_split_handles_field_first_columns_and_a_lone_symbol():
    raw = fake_download(["UPCO", "NEWCO"], "2y", "1d", False, today=NOW.date())
    assert len(split_daily(raw.swaplevel(axis=1), ["UPCO", "NEWCO"])["NEWCO"]) == 30
    assert len(split_daily(raw["UPCO"], ["UPCO"])["UPCO"]) == 300


def test_split_intraday_converts_to_et():
    raw = fake_download(SYMBOLS + ["MISSING"], "1mo", "5m", True, today=NOW.date()).tz_convert("UTC")

    frames = split_intraday(raw, SYMBOLS + ["MISSING"])

    assert set(frames) == set(SYMBOLS)
    upco = frames["UPCO"]
    assert list(upco.columns) == ["open", "high", "low", "close", "volume"]
    assert str(upco.index.tz) == "America/New_York"
    assert upco.index[-1] == pd.Timestamp("2026-11-19 08:40", tz="America/New_York")


def test_split_intraday_leaves_out_a_symbol_without_full_ohlc():
    raw = fake_download(["UPCO", "DOWNCO"], "1mo", "5m", True, today=NOW.date()).drop(columns=[("UPCO", "Open")])
    assert set(split_intraday(raw, ["UPCO", "DOWNCO"])) == {"DOWNCO"}


# --- Discount ladders and the plan that fits best ------------------------------------------------------------


def test_discount_plans_and_the_plan_choice(home):
    meta, _, _ = build()
    downco = meta["discount_plans"]["DOWNCO"]
    assert (downco["style"], downco["status"]) == ("discount", "no_buy")  # 26% off its high, but no quality data
    assert meta["discount_picks"] == []
    assert meta["plan_choice"]["UPCO"] == {"style": "trend", "alternates": [], "note": ""}
    choice = meta["plan_choice"]["DOWNCO"]
    # no buy fits a Downtrend name with no quality data, so its trend short is the best fit
    assert choice == {"style": "short", "alternates": [], "note": ""}
    short = meta["short_plans"]["DOWNCO"]
    assert short["side"] == "short" and short["status"] == "ok" and short["stop"] > short["entry"] > short["target"]
    assert meta["short_picks"] == ["DOWNCO"]
    assert meta["short_plans"]["UPCO"]["status"] == "no_buy"  # an uptrend has no short
    assert "LEVX" not in meta["plan_choice"] and "LEVX" not in meta["short_plans"]
    assert "LEVX" not in meta["day_short_plans"]  # leveraged and inverse funds are never shorted
    json.dumps(meta, allow_nan=False)


def test_a_quality_name_well_off_its_high_gets_a_discount_ladder(home):
    good = {"profit_margin": 0.3, "free_cashflow": 1e9, "debt_to_equity": 20.0}
    meta, _, _ = build(fundamentals_for=lambda symbol: good)
    plan = meta["discount_plans"]["DOWNCO"]
    assert plan["status"] == "ok" and plan["headline"] == "Discount buy: 1st tranche now, more at $70.70 and $60.60"
    assert [t["now"] for t in plan["ladder"]] == [True, False, False]
    # the buy wins, and the short is listed beside it
    assert meta["plan_choice"]["DOWNCO"] == {"style": "discount", "alternates": ["short"], "note": ""}
    assert meta["discount_picks"] == ["DOWNCO"] and meta["short_picks"] == []


def test_the_daily_download_is_five_years(home):
    periods = []

    def recording(symbols, period, interval, prepost):
        periods.append((period, interval))
        return DOWNLOAD(symbols, period, interval, prepost)

    build(download=recording)
    assert ("5y", "1d") in periods
