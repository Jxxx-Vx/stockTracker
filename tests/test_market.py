from datetime import date, datetime, time

import pytest

from tracker.config import DAY_EXIT_BAR_ET
from tracker.market import (
    ET,
    PT,
    after_close,
    format_pt_time,
    is_regular_time,
    last_regular_bar_start,
    latest_session_date,
    next_trading_day,
    nth_trading_day_after,
    previous_close_time,
    previous_trading_day,
    regular_close,
    regular_minutes_between,
    session_at,
    to_pt,
)


def pt(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=PT)


@pytest.mark.parametrize(
    "now,expected",
    [
        (pt(2026, 11, 19, 5, 0), "pre"),
        (pt(2026, 11, 19, 6, 30), "regular"),
        (pt(2026, 11, 19, 12, 59), "regular"),
        (pt(2026, 11, 19, 13, 0), "after"),
        (pt(2026, 11, 19, 17, 0), "closed"),
        (pt(2026, 11, 19, 0, 59), "closed"),
        (pt(2026, 11, 21, 10, 0), "closed"),  # Saturday
        (pt(2026, 11, 26, 7, 0), "closed"),  # Thanksgiving
        (pt(2026, 11, 27, 9, 59), "regular"),  # early close: regular ends 1:00 PM ET
        (pt(2026, 11, 27, 10, 0), "after"),
        (pt(2026, 11, 27, 13, 59), "after"),  # after-hours ends 5:00 PM ET
        (pt(2026, 11, 27, 14, 0), "closed"),
        (pt(2026, 12, 24, 10, 0), "after"),
    ],
)
def test_session_at(now, expected):
    assert session_at(now) == expected


def test_latest_session_date_weekend():
    assert latest_session_date(pt(2026, 11, 21, 10)) == date(2026, 11, 20)


def test_latest_session_date_before_premarket():
    assert latest_session_date(pt(2026, 11, 23, 0, 30)) == date(2026, 11, 20)


def test_previous_trading_day_skips_thanksgiving():
    assert previous_trading_day(date(2026, 11, 27)) == date(2026, 11, 25)


def test_to_pt_converts_et():
    assert to_pt(date(2026, 12, 9), "14:00", "ET") == pt(2026, 12, 9, 11)


def test_format_pt_time():
    assert format_pt_time(pt(2026, 12, 4, 5, 30)) == "5:30 AM"


def et(d, h, m, month=11):
    return datetime(2026, month, d, h, m, tzinfo=ET)


def test_next_trading_day_skips_weekend_and_holiday():
    assert next_trading_day(date(2026, 11, 20)) == date(2026, 11, 23)  # Friday → Monday
    assert next_trading_day(date(2026, 11, 25)) == date(2026, 11, 27)  # over Thanksgiving


def test_is_regular_time():
    assert is_regular_time(et(19, 9, 30))
    assert not is_regular_time(et(19, 9, 29))
    assert is_regular_time(et(19, 15, 59))
    assert not is_regular_time(et(19, 16, 0))
    assert not is_regular_time(et(21, 12, 0))  # Saturday
    assert is_regular_time(pt(2026, 11, 19, 6, 30))  # any zone


def test_is_regular_time_on_an_early_close_day():
    assert is_regular_time(et(27, 12, 59))
    assert not is_regular_time(et(27, 13, 0))
    assert not is_regular_time(et(27, 15, 55))
    assert not is_regular_time(et(24, 13, 0, month=12))


def test_regular_and_after_close_by_day():
    assert (regular_close(date(2026, 11, 19)), after_close(date(2026, 11, 19))) == (time(16, 0), time(20, 0))
    assert (regular_close(date(2026, 11, 27)), after_close(date(2026, 11, 27))) == (time(13, 0), time(17, 0))


def test_last_regular_bar_start():
    assert last_regular_bar_start(date(2026, 11, 19)) == time(15, 55) == DAY_EXIT_BAR_ET
    assert last_regular_bar_start(date(2026, 11, 27)) == time(12, 55)
    assert last_regular_bar_start(date(2027, 11, 26)) == time(12, 55)


def test_previous_close_time_after_an_early_close():
    assert previous_close_time(date(2026, 11, 30)) == et(27, 13, 0)
    assert previous_close_time(date(2026, 11, 20)) == et(19, 16, 0)


def test_regular_minutes_between():
    at = lambda d, h, m: datetime(2026, 11, d, h, m, tzinfo=ET)  # noqa: E731
    assert regular_minutes_between(at(19, 13, 0), at(19, 13, 5)) == 5
    assert regular_minutes_between(at(20, 15, 55), at(23, 9, 35)) == 10  # Friday close to Monday open
    assert regular_minutes_between(at(19, 15, 0), at(23, 10, 0)) == 60 + 390 + 30  # a whole Friday missed
    assert regular_minutes_between(at(19, 17, 0), at(19, 18, 0)) == 0


def test_regular_minutes_between_edges():
    assert regular_minutes_between(et(19, 13, 5), et(19, 13, 0)) == 0  # b before a
    assert regular_minutes_between(et(25, 15, 0), et(30, 9, 30)) == 60 + 210  # Thanksgiving, then a 1:00 PM close
    assert regular_minutes_between(et(27, 12, 55), et(27, 16, 0)) == 5
    assert regular_minutes_between(pt(2026, 11, 19, 10, 0), et(19, 13, 5)) == 5  # mixed zones
    assert isinstance(regular_minutes_between(et(19, 13, 0), et(19, 13, 5)), float)


def test_nth_trading_day_after_skips_thanksgiving():
    assert nth_trading_day_after(date(2026, 11, 18), 10) == date(2026, 12, 3)
    assert nth_trading_day_after(date(2026, 11, 19), 10) == date(2026, 12, 4)
    assert nth_trading_day_after(date(2026, 11, 20), 1) == date(2026, 11, 23)
