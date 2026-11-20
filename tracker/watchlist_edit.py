"""Adding and removing watchlist tickers from the page (addendum A12), by editing the text of watchlist.toml.

The file is the user's own, so it is edited rather than rewritten: comments, blank lines, the [research] block
and every other entry stay as they are. Adding appends one [[ticker]] block; removing deletes one. A change is
written, atomically, only after the new text has loaded through load_settings as exactly the old settings plus
or minus that one ticker; anything else raises WatchlistError and leaves the file byte for byte as it was.

Removing a ticker never touches data/accounts.db: open positions in it stay, and the loop still manages them.
"""

import json
import re
import tempfile
import threading
import tomllib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import yfinance as yf

from tracker.config import KINDS, WATCHLIST_MIN_DAILY_BARS, ConfigError, Settings, Ticker, load_settings
from tracker.snapshot import atomic_write_text

SYMBOL_PATTERN = r"[A-Z][A-Z0-9.\-]{0,9}"
SYMBOL_HELP = "Enter a ticker symbol, such as MU"
KIND_HELP = "Kind must be stock, etf or leveraged"
TRACKS_HELP = "Say what the fund tracks, such as 2× silver"
YAHOO_PERIOD = "3mo"
YAHOO_TIMEOUT_SECONDS = 10

_SYMBOL = re.compile(SYMBOL_PATTERN)
_TABLE_HEADER = re.compile(r"\s*\[")  # [research], [[ticker]] or any other table
_TICKER_HEADER = re.compile(r"\s*\[\[\s*ticker\s*\]\]")
_edit_lock = threading.Lock()  # the server answers on several threads: one edit at a time


class WatchlistError(ValueError):
    """The ticker can't be added or removed; the message says why, in words for the page."""


def yahoo_lookup(symbol: str) -> tuple[int, str]:
    """(daily bars Yahoo returns for the last 3 months, short name or "")."""
    ticker = yf.Ticker(symbol)
    history = ticker.history(period=YAHOO_PERIOD, interval="1d", auto_adjust=False, timeout=YAHOO_TIMEOUT_SECONDS)
    bars = int(history["Close"].notna().sum()) if "Close" in history.columns else 0
    return bars, (ticker.history_metadata or {}).get("shortName") or ""


def add_ticker(
    path: Path, symbol: str, kind: str, tracks: str = "", *, lookup: Callable[[str], tuple[int, str]] = yahoo_lookup
) -> Ticker:
    """Append the ticker to the watchlist at `path` and return it as it now loads.

    The symbol is trimmed and upper-cased. Its name, news query and only alias are Yahoo's short name (the
    symbol when Yahoo has none), and Yahoo must have at least WATCHLIST_MIN_DAILY_BARS daily bars for it.
    """
    symbol = symbol.strip().upper()
    tracks = tracks.strip()
    if not _SYMBOL.fullmatch(symbol):
        raise WatchlistError(SYMBOL_HELP)
    if kind not in KINDS:
        raise WatchlistError(KIND_HELP)
    if kind == "leveraged" and not tracks:
        raise WatchlistError(TRACKS_HELP)
    with _edit_lock:
        text, settings = _read(path)
        if symbol in {t.symbol for t in settings.tickers}:
            raise WatchlistError(f"{symbol} is already on the watchlist")
        name = _yahoo_name(lookup, symbol) or symbol
        ticker = Ticker(symbol=symbol, name=name, kind=kind, news_query=name, aliases=(name,), tracks=tracks)
        _write_checked(path, _with_block(text, ticker), replace(settings, tickers=(*settings.tickers, ticker)))
    return ticker


def remove_ticker(path: Path, symbol: str) -> None:
    """Delete the symbol's [[ticker]] block from the watchlist at `path`; KeyError when it isn't listed."""
    with _edit_lock:
        text, settings = _read(path)
        settings.by_symbol(symbol)
        lines = text.splitlines(keepends=True)
        start, end = _block_span(lines, symbol)
        kept = tuple(t for t in settings.tickers if t.symbol != symbol)
        _write_checked(path, "".join(lines[:start] + lines[end:]), replace(settings, tickers=kept))


# --- Reading and writing -------------------------------------------------------------


def _read(path: Path) -> tuple[str, Settings]:
    """The watchlist's text and settings; WatchlistError when it doesn't load as it is."""
    try:
        return path.read_text(encoding="utf-8"), load_settings(path)
    except (ConfigError, OSError, UnicodeDecodeError) as exc:
        raise WatchlistError(f"Fix watchlist.toml first: {exc}") from exc


def _yahoo_name(lookup: Callable[[str], tuple[int, str]], symbol: str) -> str:
    """Yahoo's short name for the symbol, trimmed; WatchlistError when Yahoo has too few daily bars or the
    lookup fails."""
    try:
        bars, name = lookup(symbol)
    except Exception as exc:  # whatever the network or yfinance raised, it means no usable data
        raise WatchlistError(f"Yahoo has no data for {symbol}") from exc
    if bars < WATCHLIST_MIN_DAILY_BARS:
        raise WatchlistError(f"Yahoo has no data for {symbol}")
    return name.strip() if isinstance(name, str) else ""


def _write_checked(path: Path, text: str, expected: Settings) -> None:
    """Write `text` over the watchlist atomically, once a copy of it loads as exactly `expected`.

    The copy goes in a temporary folder through load_settings, so a change that wouldn't load, or that would
    change anything but the one ticker, raises WatchlistError before the file is touched.
    """
    try:
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / path.name
            copy.write_text(text, encoding="utf-8")
            loaded = load_settings(copy)
    except (ConfigError, UnicodeError) as exc:
        raise WatchlistError(f"watchlist.toml was left as it was, because the change would not load: {exc}") from exc
    if loaded != expected:
        raise WatchlistError("watchlist.toml was left as it was, because the change would have altered other entries")
    atomic_write_text(path, text)


# --- Editing the text ----------------------------------------------------------------


def _toml_string(text: str) -> str:
    """`text` as a TOML basic string. JSON's escapes are all valid TOML; DEL, which JSON leaves raw and TOML
    forbids, is escaped as well."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def _with_block(text: str, t: Ticker) -> str:
    """`text` with a [[ticker]] block for `t` appended after one blank line."""
    lines = [
        "[[ticker]]",
        f"symbol = {_toml_string(t.symbol)}",
        f"name = {_toml_string(t.name)}",
        f"kind = {_toml_string(t.kind)}",
        f"news_query = {_toml_string(t.news_query)}",
        f"aliases = [{', '.join(_toml_string(alias) for alias in t.aliases)}]",
    ]
    if t.tracks:
        lines.append(f"tracks = {_toml_string(t.tracks)}")
    if not text or text.endswith("\n\n"):
        gap = ""
    else:
        gap = "\n" if text.endswith("\n") else "\n\n"
    return text + gap + "\n".join(lines) + "\n"


def _is_blank(line: str) -> bool:
    return not line.strip()


def _is_blank_or_comment(line: str) -> bool:
    return _is_blank(line) or line.lstrip().startswith("#")


def _block_symbol(body: list[str]) -> object:
    """The symbol a [[ticker]] block's lines set, or None when they don't parse on their own."""
    try:
        return tomllib.loads("".join(body)).get("symbol")
    except tomllib.TOMLDecodeError:
        return None


def _block_span(lines: list[str], symbol: str) -> tuple[int, int]:
    """The lines [start, end) to delete for the symbol's [[ticker]] block.

    The block runs from its header to the line before the next table header, or to the end of the file, but the
    comments and blank lines just above that header (or at the end of the file) are kept: they belong to what
    follows. When the block was followed by a blank line or the end, the blank lines that separated it from the
    text above go with it, so one blank line is left between the neighbours.
    """
    headers = [i for i, line in enumerate(lines) if _TABLE_HEADER.match(line)]
    for start, end in zip(headers, [*headers[1:], len(lines)]):
        if not _TICKER_HEADER.match(lines[start]) or _block_symbol(lines[start + 1 : end]) != symbol:
            continue
        while end > start + 1 and _is_blank_or_comment(lines[end - 1]):
            end -= 1
        if end == len(lines) or _is_blank(lines[end]):
            while start > 0 and _is_blank(lines[start - 1]):
                start -= 1
        return start, end
    raise WatchlistError(f"{symbol} isn't written as a [[ticker]] block, so remove it from watchlist.toml by hand")
