from datetime import date, datetime

import pytest

from tracker.market import (
    PT,
    format_pt_time,
    latest_session_date,
    previous_trading_day,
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
