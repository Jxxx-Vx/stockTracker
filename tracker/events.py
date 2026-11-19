"""The "Coming up" calendar: event files, yfinance earnings dates, merging and the window."""

import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from tracker.config import EVENTS_WINDOW_DAYS
from tracker.market import PT, format_pt_time, to_pt

KINDS = ("macro", "earnings", "ipo", "company", "other")
IMPACTS = ("high", "medium", "low")

# Where an event without a clock time sorts within its day, in PT.
DATE_ONLY_SORT = time(0, 0)
SESSION_SORT = {"before open": time(6, 0), "after close": time(13, 5)}

# A file entry for a ticker's earnings replaces a yfinance date this close to it.
EARNINGS_OVERRIDE_DAYS = 14


@dataclass(frozen=True)
class Event:
    day: date  # PT
    time_label: str  # "5:30 AM", "before open", "after close" or ""
    sort_key: datetime  # PT-aware
    title: str
    kind: str
    impact: str
    tickers: tuple[str, ...]
    confirmed: bool
    estimated: bool
    source: str | None


class _BadEntry(ValueError):
    """One event entry is unusable; the message says what to fix."""


def _at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, tzinfo=PT)


def _required(raw: dict, field: str):
    if field not in raw:
        raise _BadEntry(f"{field} is required")
    return raw[field]


def _choice(raw: dict, field: str, allowed: tuple[str, ...]) -> str:
    value = _required(raw, field)
    if not isinstance(value, str) or value not in allowed:
        raise _BadEntry(f"{field} must be one of {', '.join(allowed)}")
    return value


def _when(day: date, raw: dict) -> tuple[date, str, datetime]:
    """The PT day, the time label and the sort key for an entry's date, time and tz."""
    tz = raw.get("tz", "ET")
    if tz not in ("ET", "PT"):
        raise _BadEntry('tz must be "ET" or "PT"')
    if "time" not in raw:
        return day, "", _at(day, DATE_ONLY_SORT)
    clock = raw["time"]
    if isinstance(clock, str) and clock in SESSION_SORT:
        return day, clock, _at(day, SESSION_SORT[clock])
    try:
        moment = to_pt(day, clock, tz)
    except (ValueError, TypeError, KeyError):
        raise _BadEntry('time must be "HH:MM", "before open" or "after close"') from None
    return moment.date(), format_pt_time(moment), moment


def _event(raw) -> Event:
    if not isinstance(raw, dict):
        raise _BadEntry("must be an [[event]] table")

    day = _required(raw, "date")
    if not isinstance(day, date) or isinstance(day, datetime):
        raise _BadEntry("date must be a TOML date (YYYY-MM-DD)")
    title = _required(raw, "title")
    if not isinstance(title, str) or not title.strip():
        raise _BadEntry("title must be a non-empty string")
    kind = _choice(raw, "kind", KINDS)
    impact = _choice(raw, "impact", IMPACTS)
    pt_day, time_label, sort_key = _when(day, raw)

    tickers = raw.get("tickers", [])
    if not isinstance(tickers, list) or not all(isinstance(t, str) for t in tickers):
        raise _BadEntry("tickers must be a list of symbols")
    confirmed = raw.get("confirmed", False)
    if not isinstance(confirmed, bool):
        raise _BadEntry("confirmed must be true or false")
    source = raw.get("source")
    if source is not None and not isinstance(source, str):
        raise _BadEntry("source must be a string")

    return Event(
        day=pt_day,
        time_label=time_label,
        sort_key=sort_key,
        title=title.strip(),
        kind=kind,
        impact=impact,
        tickers=tuple(t.strip().upper() for t in tickers),
        confirmed=confirmed,
        estimated=False,
        source=source,
    )


def parse_events_toml(text: str, label: str) -> tuple[list[Event], list[str]]:
    """Events from an events file, plus one error line per entry that was skipped."""
    try:
        entries = tomllib.loads(text).get("event", [])
    except tomllib.TOMLDecodeError as err:
        return [], [f"{label}: {err}"]
    if not isinstance(entries, list):
        return [], [f"{label}: event must be a list of [[event]] tables"]

    events, errors = [], []
    for i, raw in enumerate(entries, start=1):
        try:
            events.append(_event(raw))
        except _BadEntry as problem:
            errors.append(f"{label} entry {i}: {problem}")
    return events, errors


def load_events(path: Path, label: str) -> tuple[list[Event], list[str]]:
    """Parse an events file; a missing file is simply no events."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeDecodeError) as err:
        return [], [f"{label}: {err}"]
    return parse_events_toml(text, label)


def earnings_events(dates: Mapping[str, list[date]], names: Mapping[str, str]) -> list[Event]:
    """One earnings event per symbol with a yfinance date; a date range is an estimate."""
    events = []
    for symbol, days in dates.items():
        if not days:
            continue
        is_range = len(days) > 1
        events.append(
            Event(
                day=days[0],
                time_label="",
                sort_key=_at(days[0], DATE_ONLY_SORT),
                title=f"{names.get(symbol, symbol)} earnings",
                kind="earnings",
                impact="medium",
                tickers=(symbol,),
                confirmed=not is_range,
                estimated=is_range,
                source=None,
            )
        )
    return events


def _normalized(title: str) -> str:
    """A title reduced to its words, so case and punctuation don't matter."""
    return " ".join(re.findall(r"[a-z0-9]+", title.lower()))


def merge_events(manual: list[Event], research: list[Event], earnings: list[Event]) -> list[Event]:
    """All three sources as one list: hand-kept beats research, and both beat yfinance."""
    manual_keys = {(e.day, _normalized(e.title)) for e in manual}
    research = [e for e in research if (e.day, _normalized(e.title)) not in manual_keys]

    file_earnings = [e for e in manual + research if e.kind == "earnings"]
    window = timedelta(days=EARNINGS_OVERRIDE_DAYS)

    def overridden(event: Event) -> bool:
        return any(
            set(event.tickers) & set(other.tickers) and abs(other.day - event.day) <= window
            for other in file_earnings
        )

    return manual + research + [e for e in earnings if not overridden(e)]


def upcoming(events: Iterable[Event], today: date, days: int = EVENTS_WINDOW_DAYS) -> list[Event]:
    """Events from today through today + days, earliest first."""
    last = today + timedelta(days=days)
    return sorted((e for e in events if today <= e.day <= last), key=lambda e: e.sort_key)
