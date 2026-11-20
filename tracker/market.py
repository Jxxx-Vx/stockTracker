"""NYSE sessions and trading days in ET, and conversion to PT for display."""

from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from tracker.config import EARLY_CLOSE_ET, NYSE_EARLY_CLOSES, NYSE_HOLIDAYS

ET = ZoneInfo("America/New_York")
PT = ZoneInfo("America/Los_Angeles")

Session = Literal["pre", "regular", "after", "closed"]

PRE_OPEN = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
AFTER_CLOSE = time(20, 0)
EARLY_AFTER_CLOSE = time(17, 0)  # after-hours end on an early-close day
BAR = timedelta(minutes=5)  # the intraday bar size fetched from Yahoo


def is_trading_day(d: date) -> bool:
    """True on weekdays that are not full-day NYSE holidays."""
    return d.weekday() < 5 and d not in NYSE_HOLIDAYS


def regular_close(d: date) -> time:
    """The ET time the regular session ends on d: 1:00 PM on early-close days, else 4:00 PM."""
    return EARLY_CLOSE_ET if d in NYSE_EARLY_CLOSES else REGULAR_CLOSE


def after_close(d: date) -> time:
    """The ET time after-hours ends on d: 5:00 PM on early-close days, else 8:00 PM."""
    return EARLY_AFTER_CLOSE if d in NYSE_EARLY_CLOSES else AFTER_CLOSE


def last_regular_bar_start(d: date) -> time:
    """The ET start of d's last regular-session 5-minute bar: 3:55 PM, or 12:55 PM on early-close days."""
    return (datetime.combine(d, regular_close(d)) - BAR).time()


def session_at(now: datetime) -> Session:
    """The session in progress at an aware datetime."""
    et = now.astimezone(ET)
    day = et.date()
    if not is_trading_day(day):
        return "closed"
    clock = et.time()
    if PRE_OPEN <= clock < REGULAR_OPEN:
        return "pre"
    if REGULAR_OPEN <= clock < regular_close(day):
        return "regular"
    if regular_close(day) <= clock < after_close(day):
        return "after"
    return "closed"


def is_regular_time(ts: datetime) -> bool:
    """True when an aware datetime falls in a trading day's regular session (that day's close excluded)."""
    return session_at(ts) == "regular"


def regular_minutes_between(a: datetime, b: datetime) -> float:
    """Minutes of regular-session time in (a, b], across days, weekends and holidays; 0 when b <= a."""
    start, end = a.astimezone(ET), b.astimezone(ET)
    minutes = 0.0
    day = start.date()
    while day <= end.date():
        if is_trading_day(day):
            opens = datetime.combine(day, REGULAR_OPEN, tzinfo=ET)
            closes = datetime.combine(day, regular_close(day), tzinfo=ET)
            overlap = min(closes, end) - max(opens, start)
            minutes += max(overlap.total_seconds(), 0.0) / 60
        day += timedelta(days=1)
    return minutes


def previous_trading_day(d: date) -> date:
    """The most recent trading day strictly before d."""
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def next_trading_day(d: date) -> date:
    """The first trading day strictly after d."""
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def nth_trading_day_after(d: date, n: int) -> date:
    """The n-th trading day strictly after d (n >= 1)."""
    for _ in range(n):
        d = next_trading_day(d)
    return d


def latest_session_date(now: datetime) -> date:
    """Today's ET date once pre-market has opened on a trading day, else the one before."""
    et = now.astimezone(ET)
    if is_trading_day(et.date()) and et.time() >= PRE_OPEN:
        return et.date()
    return previous_trading_day(et.date())


def previous_close_time(session_date: date) -> datetime:
    """The regular close (ET) of the trading day before session_date: 4:00 PM, or 1:00 PM after an early close."""
    day = previous_trading_day(session_date)
    return datetime.combine(day, regular_close(day), tzinfo=ET)


def to_pt(d: date, hhmm: str, tz: Literal["ET", "PT"]) -> datetime:
    """A wall-clock "HH:MM" on date d in the named zone, as a PT datetime."""
    zone = {"ET": ET, "PT": PT}[tz]
    return datetime.combine(d, datetime.strptime(hhmm, "%H:%M").time(), tzinfo=zone).astimezone(PT)


def format_pt_time(dt: datetime) -> str:
    """The time in PT as shown to the user, for example "5:30 AM"."""
    return dt.astimezone(PT).strftime("%I:%M %p").lstrip("0")
