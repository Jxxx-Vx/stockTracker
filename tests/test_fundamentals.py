"""Fundamentals: read from Yahoo's info, cached once per PT day, empty on any failure, never from the network
in tests; and the snapshot's Best buys built from them."""

from datetime import date

import tracker.fundamentals as fundamentals
from tests.fakes import FAKE_NOW, fake_download, fake_earnings, fake_fundamentals, fake_headlines
from tracker.config import Ticker, load_settings
from tracker.fetch import build_snapshot
from tracker.fundamentals import FIELDS, cached_fundamentals, empty, from_info
from tracker.fundamentals import yf_fundamentals as real_yf_fundamentals  # before conftest replaces it
from tracker.market import ET
from tracker.snapshot import Loaded

TODAY = date(2026, 11, 19)
TICKERS = (
    Ticker("AAA", "Aaa", "stock", "Aaa", ("Aaa",)),
    Ticker("FUND", "Fund", "etf", "Fund", ("Fund",)),
    Ticker("LEV", "Lev", "leveraged", "Lev", ("Lev",), tracks="2× silver"),
    Ticker("BBB", "Bbb", "stock", "Bbb", ("Bbb",)),
)


class Recorder:
    def __init__(self, result=None, error=None):
        self.calls, self.result, self.error = [], result, error

    def __call__(self, symbol):
        self.calls.append(symbol)
        if self.error:
            raise self.error
        return self.result or empty() | {"forward_pe": 20.0}


def test_from_info_maps_yahoo_fields_and_drops_bad_values():
    info = {"forwardPE": 17.3, "trailingPE": float("nan"), "trailingPegRatio": 1.1, "profitMargins": 0.24,
            "freeCashflow": 72_800_000_000, "debtToEquity": "n/a", "recommendationMean": 1.8,
            "numberOfAnalystOpinions": 54, "targetMeanPrice": 335.0, "revenueGrowth": True}
    found = from_info(info)
    assert set(found) == set(FIELDS)
    assert found["forward_pe"] == 17.3 and found["trailing_pe"] is None and found["peg"] == 1.1
    assert found["free_cashflow"] == 72.8e9 and found["debt_to_equity"] is None and found["analyst_count"] == 54.0
    assert found["revenue_growth"] is None and found["earnings_growth"] is None
    assert from_info({"pegRatio": 2.0, "trailingPegRatio": 1.0})["peg"] == 2.0
    assert from_info(None) == empty()


def test_yf_fundamentals_gives_empty_values_when_yahoo_fails(monkeypatch):
    class Broken:
        def __init__(self, symbol):
            raise ConnectionError("offline")

    monkeypatch.setattr(fundamentals.yf, "Ticker", Broken)
    assert real_yf_fundamentals("AAA") == empty()

    class Works:
        def __init__(self, symbol):
            self.info = {"forwardPE": 12.5}

    monkeypatch.setattr(fundamentals.yf, "Ticker", Works)
    assert real_yf_fundamentals("AAA")["forward_pe"] == 12.5


def test_tests_never_ask_yahoo():
    assert fundamentals.yf_fundamentals("AAA") == empty()


def test_cached_fundamentals_looks_up_stocks_once_per_pt_day():
    fetcher = Recorder()
    found = cached_fundamentals(TICKERS, TODAY, {}, fetcher)
    assert fetcher.calls == ["AAA", "BBB"] and set(found) == {"AAA", "BBB"}
    previous = {"fundamentals_fetched_on": TODAY.isoformat(), "fundamentals": {"AAA": {"forward_pe": 15.0}}}
    again = cached_fundamentals(TICKERS, TODAY, previous, fetcher)
    assert fetcher.calls == ["AAA", "BBB", "BBB"]  # only the one the cache lacks
    assert again["AAA"] == empty() | {"forward_pe": 15.0}
    yesterday = previous | {"fundamentals_fetched_on": "2026-11-18"}
    cached_fundamentals(TICKERS, TODAY, yesterday, fetcher)
    assert fetcher.calls[-2:] == ["AAA", "BBB"]


def test_cached_fundamentals_survives_a_failing_lookup():
    found = cached_fundamentals(TICKERS, TODAY, {}, Recorder(error=RuntimeError("boom")))
    assert found == {"AAA": empty(), "BBB": empty()}
    odd = cached_fundamentals(TICKERS, TODAY, {}, lambda s: {"forward_pe": float("inf"), "junk": 1})
    assert odd["AAA"] == empty()


def build(previous=None, **deps):
    deps = {"download": lambda *a: fake_download(*a, today=FAKE_NOW.astimezone(ET).date()),
            "headlines_for": fake_headlines, "earnings_for": fake_earnings} | deps
    return build_snapshot(load_settings(), FAKE_NOW, previous, **deps)


def test_snapshot_stores_fundamentals_and_best_scores(home):
    meta, daily, intraday = build(fundamentals_for=fake_fundamentals)
    assert meta["fundamentals_fetched_on"] == "2026-11-19"
    assert set(meta["fundamentals"]) == {"UPCO", "DOWNCO", "NEWCO"}  # stocks only
    assert meta["fundamentals"]["DOWNCO"]["forward_pe"] == 11.8
    rows = {r["symbol"]: r for r in meta["trend"]}
    assert rows["NEWCO"]["best"] is None and rows["LEVX"]["best"] is None
    for symbol in ("UPCO", "DOWNCO"):
        best = rows[symbol]["best"]
        assert [c["key"] for c in best["components"]] == ["trend", "value", "quality", "analysts", "resilience", "news"]
        assert best["total"] is not None and best["available"] == 6
        assert all(1 <= len(c["reasons"]) <= 3 for c in best["components"])
    value = {c["key"]: c for c in rows["DOWNCO"]["best"]["components"]}["value"]
    assert value["reasons"][0] == "Forward P/E 11.8 — 1st cheapest of 2"
    assert meta["best_picks"] == sorted(["UPCO", "DOWNCO"], key=lambda s: -rows[s]["best"]["total"])
    assert meta["trend_picks"] == ["UPCO"]  # the Rules account's list is unchanged

    again = Recorder()
    build(Loaded(meta, daily, intraday), fundamentals_for=again)
    assert again.calls == []  # the same PT day reuses the snapshot's


def test_snapshot_without_fundamentals_still_scores(home):
    meta, _, _ = build()  # conftest's stand-in: every field missing
    best = {r["symbol"]: r["best"] for r in meta["trend"] if r["best"]}
    assert set(best) == {"UPCO", "DOWNCO"}
    upco = {c["key"]: c for c in best["UPCO"]["components"]}
    assert upco["value"]["score"] is None and upco["value"]["na"] == "no data"
    assert best["UPCO"]["available"] == 3 and best["UPCO"]["note"] == "Reweighted over the 3 parts with data"
