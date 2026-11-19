"""NYSE sessions and trading days in ET, and conversion to PT for display."""

from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from tracker.config import NYSE_HOLIDAYS

ET = ZoneInfo("America/New_York")
PT = ZoneInfo("America/Los_Angeles")

Session = Literal["pre", "regular", "after", "closed"]

PRE_OPEN = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
AFTER_CLOSE = time(20, 0)


def is_trading_day(d: date) -> bool:
    """True on weekdays that are not full-day NYSE holidays."""
    return d.weekday() < 5 and d not in NYSE_HOLIDAYS


def session_at(now: datetime) -> Session:
    """The session in progress at an aware datetime."""
    et = now.astimezone(ET)
    if not is_trading_day(et.date()):
        return "closed"
    clock = et.time()
    if PRE_OPEN <= clock < REGULAR_OPEN:
        return "pre"
    if REGULAR_OPEN <= clock < REGULAR_CLOSE:
        return "regular"
    if REGULAR_CLOSE <= clock < AFTER_CLOSE:
        return "after"
    return "closed"


def previous_trading_day(d: date) -> date:
    """The most recent trading day strictly before d."""
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def latest_session_date(now: datetime) -> date:
    """Today's ET date once pre-market has opened on a trading day, else the one before."""
    et = now.astimezone(ET)
    if is_trading_day(et.date()) and et.time() >= PRE_OPEN:
        return et.date()
    return previous_trading_day(et.date())


def previous_close_time(session_date: date) -> datetime:
    """16:00 ET on the trading day before session_date."""
    return datetime.combine(previous_trading_day(session_date), REGULAR_CLOSE, tzinfo=ET)


def to_pt(d: date, hhmm: str, tz: Literal["ET", "PT"]) -> datetime:
    """A wall-clock "HH:MM" on date d in the named zone, as a PT datetime."""
    zone = {"ET": ET, "PT": PT}[tz]
    return datetime.combine(d, datetime.strptime(hhmm, "%H:%M").time(), tzinfo=zone).astimezone(PT)


def format_pt_time(dt: datetime) -> str:
    """The time in PT as shown to the user, for example "5:30 AM"."""
    return dt.astimezone(PT).strftime("%I:%M %p").lstrip("0")
