from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import FIXTURES
from tracker.config import Ticker
from tracker.news import (
    Headline,
    add_sentiment,
    all_news,
    dedupe,
    display_headlines,
    fetch_headlines,
    google_news_url,
    names_ticker,
    normalize_title,
    parse_feed,
    safe_http_url,
    strip_source_suffix,
    tone_word,
    yahoo_rss_url,
)

MU = Ticker(symbol="MU", name="Micron Technology", kind="stock", news_query="Micron", aliases=("Micron",))
GLD = Ticker(symbol="GLD", name="SPDR Gold Shares", kind="etf", news_query="gold price", aliases=("gold",))
NVDA = Ticker(symbol="NVDA", name="Nvidia", kind="stock", news_query="Nvidia", aliases=("Nvidia",))
AT = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)
SINCE = AT - timedelta(hours=72)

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


def tone_of(title):
    return tone_word(add_sentiment([h(title)])[0].compound)


@pytest.mark.parametrize("title", [
    "Oracle shares drop 65% from record",
    "Gold falls more than 30% from January record high",
    "Gold, Silver Prices Crash Up to 7%… Massive Sell-Off",
    "Anthropic shares fall 6% in premarket amid AI selloff",
    "Oracle Stock Just Closed at Its Lowest Price Since April 2024",
])
def test_finance_lexicon_reads_market_drops_as_negative(title):
    assert tone_of(title) == "negative"


@pytest.mark.parametrize("title", [
    "Nvidia stock jumps after earnings beat and raised guidance",
    "Analyst upgrades Tesla to outperform as shares rally",
    "AMD shares surge to record high on bullish AI outlook",
])
def test_finance_lexicon_reads_market_gains_as_positive(title):
    assert tone_of(title) == "positive"


def test_finance_lexicon_keeps_a_filing_headline_from_reading_strongly_positive():
    compound = add_sentiment([h("Apple Inc. $AAPL Holdings Trimmed by Convergence Financial LLC")])[0].compound
    assert compound <= 0.3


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


# --- What the page shows (A14) ------------------------------------------------


def story(title, hours_ago=1.0, url="https://example.com/a", compound=0.0):
    return Headline(title, "Test", url, AT - timedelta(hours=hours_ago), compound)


def test_display_headlines_only_those_naming_the_ticker():
    rows = display_headlines([story("Micron raises forecast"), story("Chip stocks slide")], MU, SINCE)
    assert rows == [
        {
            "title": "Micron raises forecast",
            "source": "Test",
            "url": "https://example.com/a",
            "published": "2026-11-19T11:00:00+00:00",
            "tone": "mixed",
            "key": False,
        }
    ]


def test_display_headlines_respect_since():
    headlines = [story("Micron new", 1), story("Micron on the edge", 72), story("Micron old", 73)]
    assert [r["title"] for r in display_headlines(headlines, MU, SINCE)] == ["Micron new", "Micron on the edge"]


def test_display_headlines_put_key_ones_first():
    oldest = story("Micron one", 3, url="https://example.com/1")
    middle = story("Micron two", 2, url="https://example.com/2")
    newest = story("Micron three", 1, url="https://example.com/3")
    rows = display_headlines([middle, oldest, newest], MU, SINCE, key_urls={"https://example.com/1"})
    assert [r["title"] for r in rows] == ["Micron one", "Micron three", "Micron two"]
    assert [r["key"] for r in rows] == [True, False, False]


def test_display_headlines_never_key_an_empty_link():
    assert display_headlines([story("Micron", url="")], MU, SINCE, key_urls={""})[0]["key"] is False


def test_display_headlines_drop_links_that_are_not_http():
    hostile = story("<img src=x onerror=alert(1)> Micron", 1, url="javascript:alert(1)", compound=-0.4)
    fine = story("Micron fine", 2, url="https://example.com/a", compound=0.4)
    rows = display_headlines([hostile, fine], MU, SINCE)
    assert [r["url"] for r in rows] == ["", "https://example.com/a"]
    assert rows[0]["title"] == "<img src=x onerror=alert(1)> Micron"  # raw text: the page escapes it
    assert [r["tone"] for r in rows] == ["negative", "positive"]


@pytest.mark.parametrize(
    "url, shown",
    [
        ("https://example.com/a", "https://example.com/a"),
        ("http://example.com/a?b=1", "http://example.com/a?b=1"),
        ("HTTPS://EXAMPLE.COM/A", "HTTPS://EXAMPLE.COM/A"),
        ("javascript:alert(1)", ""),
        (" javascript:alert(1)", ""),
        ("java\nscript:alert(1)", ""),
        ("data:text/html,<script>alert(1)</script>", ""),
        ("//example.com/a", ""),
        ("/relative/path", ""),
        ("http://[::1", ""),  # urlsplit raises on a broken IPv6 host
        ("", ""),
    ],
)
def test_safe_http_url(url, shown):
    assert safe_http_url(url) == shown


def test_tone_word():
    assert [tone_word(v) for v in (0.11, 0.10, -0.10, -0.11)] == ["positive", "mixed", "mixed", "negative"]


def test_all_news_merges_the_same_story_across_tickers():
    title = "Micron and Nvidia rally on AI demand"
    headlines = {
        "MU": [story(title, 2, url="https://example.com/mu"), story("Micron raises forecast", 3)],
        "NVDA": [story(title, 1, url="https://example.com/nvda"), story("Nvidia unveils a chip", 0.5)],
    }
    rows = all_news(headlines, [MU, NVDA], SINCE, {"MU": {"https://example.com/mu"}})
    assert [(r["title"], r["tickers"]) for r in rows] == [
        ("Nvidia unveils a chip", ["NVDA"]),
        (title, ["MU", "NVDA"]),
        ("Micron raises forecast", ["MU"]),
    ]
    merged = rows[1]
    assert merged["url"] == "https://example.com/nvda"  # the newest copy
    assert merged["published"] == "2026-11-19T11:00:00+00:00"
    assert merged["key"] is True  # key under MU
    assert [r["key"] for r in rows] == [False, True, False]


def test_all_news_leaves_out_what_names_no_ticker():
    headlines = {"MU": [story("Chip stocks slide")], "NVDA": []}
    assert all_news(headlines, [MU, NVDA, GLD], SINCE, {}) == []
