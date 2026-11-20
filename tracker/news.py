"""Per-ticker headlines from Google News and Yahoo Finance RSS, with VADER tone, and what the page shows of them."""

import logging
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from urllib.parse import quote_plus, urlsplit

import feedparser
import requests
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

from tracker.config import SENTIMENT_WORD_CUTOFF, Ticker

log = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 15
USER_AGENT = "Mozilla/5.0 (compatible; stock-tracker/1.0)"
MAX_SOURCE_SUFFIX_CHARS = 40
LINK_SCHEMES = ("http", "https")

# Market words VADER's general lexicon misses or misreads, as single tokens with valences in its -4..+4 range.
# "record" is left out: "record high" and "drop from record" carry their tone in the other word.
# Words ambiguous in finance ("short", "call", "put", "bear") stay neutral.
FINANCE_LEXICON = {
    # Negative
    "drop": -1.8, "drops": -1.8, "dropped": -1.8, "dropping": -1.8,
    "fall": -1.8, "falls": -1.8, "fell": -1.8, "falling": -1.8,
    "plunge": -2.8, "plunges": -2.8, "plunged": -2.8, "plunging": -2.8,
    "plummet": -3.0, "plummets": -3.0, "plummeted": -3.0, "plummeting": -3.0,
    "crash": -3.0, "crashes": -3.0, "crashed": -3.0,
    "tumble": -2.4, "tumbles": -2.4, "tumbled": -2.4,
    "slump": -2.2, "slumps": -2.2, "slumped": -2.2,
    "sink": -1.8, "sinks": -1.8, "sank": -1.8,
    "slide": -1.5, "slides": -1.5, "slid": -1.5,
    "selloff": -2.5, "sell-off": -2.5,
    "downgrade": -2.0, "downgrades": -2.0, "downgraded": -2.0,
    "misses": -1.8, "missed": -1.8,
    "lowest": -1.8, "losses": -1.8, "bearish": -2.0,
    "cuts": -1.2, "layoffs": -2.0, "probe": -1.5, "lawsuit": -1.8, "recall": -1.5,
    "warning": -1.5, "warns": -1.5, "weak": -1.8, "weakness": -1.8,
    "decline": -1.6, "declines": -1.6, "declined": -1.6,
    "underperform": -1.8, "underperforms": -1.8,
    # Positive
    "surge": 2.4, "surges": 2.4, "surged": 2.4, "surging": 2.4,
    "soar": 2.6, "soars": 2.6, "soared": 2.6, "soaring": 2.6,
    "jump": 1.8, "jumps": 1.8, "jumped": 1.8,
    "rally": 2.0, "rallies": 2.0, "rallied": 2.0,
    "climb": 1.6, "climbs": 1.6, "climbed": 1.6,
    "gain": 1.6, "gains": 1.6, "gained": 1.6,
    "beat": 1.8, "beats": 1.8,
    "upgrade": 2.0, "upgrades": 2.0, "upgraded": 2.0,
    "bullish": 2.0, "outperform": 1.8, "outperforms": 1.8,
    "raises": 1.2, "raised": 1.2, "buyback": 1.5,
}

_analyzer = SentimentIntensityAnalyzer()
_analyzer.lexicon.update(FINANCE_LEXICON)


@dataclass
class Headline:
    title: str
    source: str
    url: str
    published: datetime  # UTC-aware
    compound: float = 0.0


def strip_source_suffix(title: str) -> tuple[str, str | None]:
    """Split a trailing " - Source" off a title; (title, None) when there is none."""
    head, separator, tail = title.rpartition(" - ")
    tail = tail.strip()
    if separator and tail and len(tail) <= MAX_SOURCE_SUFFIX_CHARS:
        return head.strip(), tail
    return title, None


def normalize_title(title: str) -> str:
    """Lowercase, alphanumerics and single spaces only: the de-duplication key."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", title.lower()).split())


def google_news_url(t: Ticker) -> str:
    query = f"{t.news_query} stock" if t.kind == "stock" else t.news_query
    return f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"


def yahoo_rss_url(symbol: str) -> str:
    return f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}&region=US&lang=en-US"


def parse_feed(raw: bytes, default_source: str, strip_suffix: bool) -> list[Headline]:
    """Headlines from one RSS document; entries without a date are dropped."""
    headlines = []
    for entry in feedparser.parse(raw).entries:
        parsed_time = entry.get("published_parsed") or entry.get("updated_parsed")
        if not parsed_time:
            continue
        title = entry.get("title", "").strip()
        suffix = None
        if strip_suffix:
            title, suffix = strip_source_suffix(title)
        source = entry.get("source", {}).get("title") or suffix or default_source
        headlines.append(
            Headline(
                title=title,
                source=source,
                url=entry.get("link", ""),
                published=datetime(*parsed_time[:6], tzinfo=timezone.utc),
            )
        )
    return headlines


def dedupe(headlines: Iterable[Headline]) -> list[Headline]:
    """Newest first, keeping the newest of any headlines whose titles normalize alike."""
    unique = []
    seen = set()
    for headline in sorted(headlines, key=lambda h: h.published, reverse=True):
        key = normalize_title(headline.title)
        if key not in seen:
            seen.add(key)
            unique.append(headline)
    return unique


def add_sentiment(headlines: Iterable[Headline]) -> list[Headline]:
    """Copies of the headlines with VADER's compound score for each title."""
    return [replace(h, compound=_analyzer.polarity_scores(h.title)["compound"]) for h in headlines]


def names_ticker(title: str, t: Ticker) -> bool:
    """Whether the title names the ticker by symbol (2+ characters) or by alias."""
    if len(t.symbol) >= 2 and re.search(rf"\b{re.escape(t.symbol)}\b", title):
        return True
    return any(re.search(rf"\b{re.escape(alias)}\b", title, re.IGNORECASE) for alias in t.aliases)


def http_get(url: str) -> bytes:
    response = requests.get(url, timeout=HTTP_TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    return response.content


def fetch_headlines(t: Ticker, get: Callable[[str], bytes] = http_get) -> list[Headline]:
    """Both feeds merged, de-duplicated and scored; a feed that fails is skipped."""
    feeds = (
        (google_news_url(t), "Google News", True),
        (yahoo_rss_url(t.symbol), "Yahoo Finance", False),
    )
    headlines = []
    for url, label, strip_suffix in feeds:
        try:
            headlines += parse_feed(get(url), label, strip_suffix)
        except Exception:
            log.warning("%s: %s feed failed, skipping it", t.symbol, label, exc_info=True)
    return add_sentiment(dedupe(headlines))


# --- What the page shows (addendum A14) ---------------------------------------


def safe_http_url(url: str) -> str:
    """The URL when its scheme is http or https, else "": a javascript: or data: link never reaches the page."""
    try:
        scheme = urlsplit(url).scheme
    except ValueError:  # e.g. a broken IPv6 host
        return ""
    return url if scheme in LINK_SCHEMES else ""


def tone_word(compound: float) -> str:
    """A VADER compound score in words: "positive" or "negative" beyond ±SENTIMENT_WORD_CUTOFF, else "mixed"."""
    if compound > SENTIMENT_WORD_CUTOFF:
        return "positive"
    if compound < -SENTIMENT_WORD_CUTOFF:
        return "negative"
    return "mixed"


def display_headlines(
    headlines: Iterable[Headline], t: Ticker, since: datetime, key_urls: Collection[str] = ()
) -> list[dict]:
    """The headlines shown for a ticker: only those naming it, published at or after `since`.

    Key ones (their URL is in `key_urls`) come first, then newest first. Titles stay raw text for the page to
    escape; a link that isn't http(s) becomes "".
    """
    shown = [h for h in headlines if h.published >= since and names_ticker(h.title, t)]
    rows = [
        {
            "title": h.title,
            "source": h.source,
            "url": safe_http_url(h.url),
            "published": h.published.isoformat(),
            "tone": tone_word(h.compound),
            "key": bool(h.url) and h.url in key_urls,
        }
        for h in sorted(shown, key=lambda h: h.published, reverse=True)
    ]
    return sorted(rows, key=lambda row: not row["key"])  # stable, so each group stays newest first


def all_news(
    headlines: Mapping[str, list[Headline]],
    tickers: Iterable[Ticker],
    since: datetime,
    key_urls: Mapping[str, Collection[str]],
) -> list[dict]:
    """Every ticker's display headlines in one list, newest first, each with the "tickers" it names.

    A story under several tickers (titles that normalize alike) is one row: its newest copy, listing every
    ticker in watchlist order, and key when it is key for any of them.
    """
    stories: dict[str, dict] = {}
    for t in tickers:
        for row in display_headlines(headlines.get(t.symbol, []), t, since, key_urls.get(t.symbol, ())):
            story = stories.setdefault(normalize_title(row["title"]), row | {"tickers": []})
            key = story["key"] or row["key"]
            if _published(row) > _published(story):
                story.update(row)
            story["key"] = key
            if t.symbol not in story["tickers"]:
                story["tickers"].append(t.symbol)
    return sorted(stories.values(), key=_published, reverse=True)


def _published(row: dict) -> datetime:
    return datetime.fromisoformat(row["published"])
