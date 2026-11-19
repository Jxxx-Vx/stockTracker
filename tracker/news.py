"""Per-ticker headlines from Google News and Yahoo Finance RSS, with VADER tone."""

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from urllib.parse import quote_plus

import feedparser
import requests
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

from tracker.config import Ticker

log = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 15
USER_AGENT = "Mozilla/5.0 (compatible; stock-tracker/1.0)"
MAX_SOURCE_SUFFIX_CHARS = 40

_analyzer = SentimentIntensityAnalyzer()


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
