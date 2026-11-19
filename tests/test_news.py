from datetime import datetime, timezone

import pytest

from tests.conftest import FIXTURES
from tracker.config import Ticker
from tracker.news import (
    Headline,
    add_sentiment,
    dedupe,
    fetch_headlines,
    google_news_url,
    names_ticker,
    normalize_title,
    parse_feed,
    strip_source_suffix,
    yahoo_rss_url,
)

MU = Ticker(symbol="MU", name="Micron Technology", kind="stock", news_query="Micron", aliases=("Micron",))
GLD = Ticker(symbol="GLD", name="SPDR Gold Shares", kind="etf", news_query="gold price", aliases=("gold",))

GOOGLE_RAW = (FIXTURES / "google_news_mu.xml").read_bytes()
YAHOO_RAW = (FIXTURES / "yahoo_mu.xml").read_bytes()


def h(title, published=datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)):
    return Headline(title=title, source="Test", url="https://example.com", published=published)


def test_strip_source_suffix():
    assert strip_source_suffix("Micron beats estimates - Reuters") == ("Micron beats estimates", "Reuters")
    assert strip_source_suffix("No suffix here") == ("No suffix here", None)


def test_strip_source_suffix_keeps_long_tail():
    title = "Micron results - what the numbers mean for every memory chip investor this year"
    assert strip_source_suffix(title) == (title, None)


def test_normalize_title():
    assert normalize_title("  Micron's Q4:  Beats — again! ") == "micron s q4 beats again"


def test_parse_google_fixture():
    headlines = parse_feed(GOOGLE_RAW, "Google News", strip_suffix=True)
    assert len(headlines) == 3
    for headline in headlines:
        assert " - Reuters" not in headline.title
        assert headline.source == "Reuters"
        assert headline.published.tzinfo is not None
    assert headlines[0].title == "Micron beats estimates on AI memory demand"
    assert headlines[0].url == "https://news.google.com/rss/articles/one"
    assert headlines[0].published == datetime(2026, 11, 18, 14, 30, tzinfo=timezone.utc)


def test_parse_yahoo_fixture_uses_default_source():
    headlines = parse_feed(YAHOO_RAW, "Yahoo Finance", strip_suffix=False)
    assert [headline.source for headline in headlines] == ["Yahoo Finance", "Yahoo Finance"]


def test_parse_feed_drops_entries_without_date():
    raw = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
    <item><title>Undated headline</title><link>https://example.com/a</link></item>
    <item><title>Dated headline</title><link>https://example.com/b</link>
    <pubDate>Wed, 18 Nov 2026 18:00:00 GMT</pubDate></item></channel></rss>"""
    assert [headline.title for headline in parse_feed(raw, "Test", strip_suffix=False)] == ["Dated headline"]


def test_dedupe_across_feeds():
    google = parse_feed(GOOGLE_RAW, "Google News", strip_suffix=True)
    yahoo = parse_feed(YAHOO_RAW, "Yahoo Finance", strip_suffix=False)
    unique = dedupe(google + yahoo)
    assert len(unique) == 4
    published = [headline.published for headline in unique]
    assert published == sorted(published, reverse=True)
    assert unique[0].title == "Micron unveils new data center memory chips"
    titles = [normalize_title(headline.title) for headline in unique]
    assert len(set(titles)) == 4


def test_fetch_headlines_survives_failing_feed():
    def get(url):
        if url == yahoo_rss_url("MU"):
            raise OSError("403 Forbidden")
        assert url == google_news_url(MU)
        return GOOGLE_RAW

    headlines = fetch_headlines(MU, get=get)
    assert len(headlines) == 3
    assert {headline.source for headline in headlines} == {"Reuters"}


def test_fetch_headlines_merges_both_feeds_with_sentiment():
    feeds = {google_news_url(MU): GOOGLE_RAW, yahoo_rss_url("MU"): YAHOO_RAW}
    headlines = fetch_headlines(MU, get=feeds.__getitem__)
    assert len(headlines) == 4
    assert any(headline.source == "Yahoo Finance" for headline in headlines)
    assert any(headline.compound != 0.0 for headline in headlines)


def test_sentiment_positive():
    assert add_sentiment([h("Micron soars on record profit")])[0].compound > 0.3


@pytest.mark.parametrize("title,symbol,aliases,expected", [
    ("Micron raises guidance", "MU", ("Micron",), True), ("Chipmakers rally", "MU", ("Micron",), False),
    ("MU shares jump", "MU", ("Micron",), True), ("Gold hits record", "GLD", ("gold",), True),
    ("Goldman Sachs upgrades banks", "GLD", ("gold",), False),
    ("O'Reilly beats", "O", ("Realty Income",), False), ("Realty Income raises dividend", "O", ("Realty Income",), True),
])
def test_names_ticker(title, symbol, aliases, expected):
    ticker = Ticker(symbol=symbol, name=symbol, kind="stock", news_query=symbol, aliases=aliases)
    assert names_ticker(title, ticker) is expected


def test_names_ticker_symbol_is_case_sensitive():
    assert names_ticker("Why mu matters in physics", MU) is False


def test_google_url_appends_stock_only_for_stocks():
    assert "q=Micron+stock&" in google_news_url(MU)
    gld_url = google_news_url(GLD)
    assert "q=gold+price&" in gld_url
    assert "stock" not in gld_url
    assert gld_url == "https://news.google.com/rss/search?q=gold+price&hl=en-US&gl=US&ceid=US:en"


def test_yahoo_url():
    assert yahoo_rss_url("MU") == "https://feeds.finance.yahoo.com/rss/2.0/headline?s=MU&region=US&lang=en-US"
