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


def yahoo_lookup(symbol: str) -> tuple[int, str, str, str]:
    """(daily bars Yahoo returns for the last 3 months, short name, long name, instrument type such as "ETF" or
    "EQUITY"); the strings are "" when Yahoo has none. The short name is often cut off ("…Semiconductor Bu"),
    so the long name is the one used when there is one."""
    ticker = yf.Ticker(symbol)
    history = ticker.history(period=YAHOO_PERIOD, interval="1d", auto_adjust=False, timeout=YAHOO_TIMEOUT_SECONDS)
    bars = int(history["Close"].notna().sum()) if "Close" in history.columns else 0
    meta = ticker.history_metadata or {}
    return bars, meta.get("shortName") or "", meta.get("longName") or "", meta.get("instrumentType") or ""


# Leveraged and inverse funds, read from the fund's name: "Direxion Daily Semiconductor Bull 3X Shares",
# "ProShares UltraPro Short QQQ", "ProShares Ultra Silver", "GraniteShares 2x Long NVDA Daily ETF".
_MULTIPLE = re.compile(r"(?<![\w.])(\d(?:\.\d+)?)\s*[xX×](?![\w])")
_ULTRA_PRO = re.compile(r"\bUltraPro\b", re.I)
_ULTRA = re.compile(r"\bUltra\b", re.I)
_INVERSE = re.compile(r"\b(Bear|Short|Inverse)\b", re.I)
_LEVERAGED_WORD = re.compile(r"\bLeveraged\b", re.I)
_BOILERPLATE = re.compile(
    r"\b(Direxion|ProShares|GraniteShares|Tradr|Defiance|Leverage\s+Shares|MicroSectors|T-Rex|Daily|UltraPro|Ultra|"
    r"Bull|Bear|Long|Short|Inverse|Leveraged|Shares|ETF|ETN|Fund|Trust|Index)\b|\d(?:\.\d+)?\s*[xX×]",
    re.I,
)


def leverage_of(name: str) -> tuple[float, bool] | None:
    """(multiple, inverse) when the fund's name says it is leveraged or inverse, else None."""
    if not name:
        return None
    found = _MULTIPLE.search(name)
    multiple = float(found.group(1)) if found else 3.0 if _ULTRA_PRO.search(name) else 2.0 if _ULTRA.search(name) else 1.0
    inverse = bool(_INVERSE.search(name))
    if multiple > 1 or inverse or _LEVERAGED_WORD.search(name):
        return multiple, inverse
    return None


def tracks_of(name: str, multiple: float, inverse: bool) -> str:
    """What a leveraged fund tracks, in the watchlist's words: "3× Semiconductor", "3× inverse QQQ"."""
    subject = " ".join(_BOILERPLATE.sub(" ", name).split()) or "its index"
    return f"{multiple:g}× {'inverse ' if inverse else ''}{subject}"


def add_ticker(
    path: Path, symbol: str, kind: str, tracks: str = "", *, lookup: Callable[[str], tuple] = yahoo_lookup
) -> Ticker:
    """Append the ticker to the watchlist at `path` and return it as it now loads.

    The symbol is trimmed and upper-cased. Its name, news query and only alias are Yahoo's name (the long one
    when Yahoo has it, else the short one, else the symbol), and Yahoo must have at least WATCHLIST_MIN_DAILY_BARS
    daily bars for it. A fund whose name says it is leveraged or inverse ("Bull 3X", "UltraPro Short") is added
    as leveraged (day trades only) whatever kind was chosen, with what it tracks worked out from its name when
    none was given; an ETF chosen as a stock is added as an etf.
    """
    symbol = symbol.strip().upper()
    tracks = tracks.strip()
    if not _SYMBOL.fullmatch(symbol):
        raise WatchlistError(SYMBOL_HELP)
    if kind not in KINDS:
        raise WatchlistError(KIND_HELP)
    with _edit_lock:
        text, settings = _read(path)
        if symbol in {t.symbol for t in settings.tickers}:
            raise WatchlistError(f"{symbol} is already on the watchlist")
        name, instrument = _yahoo_name(lookup, symbol)
        name = name or symbol
        leverage = leverage_of(name) if instrument != "EQUITY" else None
        if leverage:
            kind = "leveraged"
            tracks = tracks or tracks_of(name, *leverage)
        elif kind == "stock" and instrument == "ETF":
            kind = "etf"
        if kind == "leveraged" and not tracks:
            raise WatchlistError(TRACKS_HELP)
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


def _yahoo_name(lookup: Callable[[str], tuple], symbol: str) -> tuple[str, str]:
    """Yahoo's name for the symbol (the long one when there is one), trimmed, and its instrument type ("" when
    unknown); WatchlistError when Yahoo has too few daily bars or the lookup fails. A lookup may answer
    (bars, short name) or (bars, short name, long name, instrument type)."""
    try:
        bars, short, *rest = lookup(symbol)
    except Exception as exc:  # whatever the network or yfinance raised, it means no usable data
        raise WatchlistError(f"Yahoo has no data for {symbol}") from exc
    if bars < WATCHLIST_MIN_DAILY_BARS:
        raise WatchlistError(f"Yahoo has no data for {symbol}")
    long_name, instrument = (list(rest) + ["", ""])[:2]
    clean = lambda v: v.strip() if isinstance(v, str) else ""  # noqa: E731
    return clean(long_name) or clean(short), clean(instrument).upper()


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
