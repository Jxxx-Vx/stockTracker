from datetime import date, datetime, timedelta

import pytest

from tracker.config import ROOT
from tracker.events import (
    Event,
    earnings_events,
    load_events,
    merge_events,
    parse_events_toml,
    upcoming,
)
from tracker.market import PT

GOOD = """
[[event]]
date = 2026-12-09
time = "14:00"
tz = "ET"
title = "Fed rate decision + new projections"
kind = "macro"
impact = "high"
tickers = []
confirmed = true
source = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
"""

GOOD2 = """
[[event]]
date = 2026-12-09
time = "after close"
title = "Broadcom earnings"
kind = "earnings"
impact = "high"
tickers = ["AVGO"]
confirmed = true
"""


def entry(**overrides) -> str:
    """One [[event]] table; a field set to None is left out."""
    fields = {"date": "2026-12-09", "title": '"x"', "kind": '"macro"', "impact": '"high"'} | overrides
    lines = [f"{key} = {value}" for key, value in fields.items() if value is not None]
    return "[[event]]\n" + "\n".join(lines) + "\n"


def make(day: date, title: str = "x", kind: str = "macro", tickers: tuple[str, ...] = ()) -> Event:
    return Event(
        day=day,
        time_label="",
        sort_key=datetime(day.year, day.month, day.day, tzinfo=PT),
        title=title,
        kind=kind,
        impact="high",
        tickers=tickers,
        confirmed=True,
        estimated=False,
        source=None,
    )


def test_time_converted_to_pt():
    ev, errs = parse_events_toml(GOOD, "events.toml")
    assert errs == []
    assert ev[0].time_label == "11:00 AM"
    assert ev[0].day == date(2026, 12, 9)
    assert ev[0].sort_key == datetime(2026, 12, 9, 11, 0, tzinfo=PT)
    assert ev[0].title == "Fed rate decision + new projections"
    assert (ev[0].kind, ev[0].impact, ev[0].tickers) == ("macro", "high", ())
    assert ev[0].confirmed is True and ev[0].estimated is False
    assert ev[0].source == "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"


def test_tz_defaults_to_et_and_pt_is_kept():
    ev, errs = parse_events_toml(entry(time='"8:30"') + entry(time='"08:30"', tz='"PT"'), "events.toml")
    assert errs == []
    assert [e.time_label for e in ev] == ["5:30 AM", "8:30 AM"]


def test_late_et_time_keeps_the_pt_day():
    ev, errs = parse_events_toml(entry(time='"01:00"'), "events.toml")
    assert errs == []
    assert ev[0].day == date(2026, 12, 8) and ev[0].time_label == "10:00 PM"


def test_after_close_label():
    ev, errs = parse_events_toml(GOOD2, "events.toml")
    assert errs == []
    assert ev[0].time_label == "after close"
    assert ev[0].sort_key == datetime(2026, 12, 9, 13, 5, tzinfo=PT)
    assert ev[0].tickers == ("AVGO",)
    assert ev[0].source is None


def test_before_open_and_date_only_sort_keys():
    ev, errs = parse_events_toml(entry(time='"before open"') + entry(), "events.toml")
    assert errs == []
    assert ev[0].time_label == "before open"
    assert ev[0].sort_key == datetime(2026, 12, 9, 6, 0, tzinfo=PT)
    assert ev[1].time_label == ""
    assert ev[1].sort_key == datetime(2026, 12, 9, 0, 0, tzinfo=PT)
    assert ev[1].confirmed is False


def test_bad_entry_skipped_with_error():
    ev, errs = parse_events_toml(GOOD + '[[event]]\ndate = "soon"\ntitle = "x"\nkind="macro"\nimpact="high"\n' + GOOD2, "events.toml")
    assert len(ev) == 2 and errs == ["events.toml entry 2: date must be a TOML date (YYYY-MM-DD)"]


@pytest.mark.parametrize(
    "overrides, problem",
    [
        ({"date": None}, "date is required"),
        ({"date": "2026-12-09T14:00:00"}, "date must be a TOML date (YYYY-MM-DD)"),
        ({"date": "20261209"}, "date must be a TOML date (YYYY-MM-DD)"),
        ({"title": None}, "title is required"),
        ({"title": '""'}, "title must be a non-empty string"),
        ({"title": "5"}, "title must be a non-empty string"),
        ({"kind": None}, "kind is required"),
        ({"kind": '"party"'}, "kind must be one of macro, earnings, ipo, company, other"),
        ({"kind": "[]"}, "kind must be one of macro, earnings, ipo, company, other"),
        ({"impact": None}, "impact is required"),
        ({"impact": '"huge"'}, "impact must be one of high, medium, low"),
        ({"impact": "3"}, "impact must be one of high, medium, low"),
        ({"time": '"2pm"'}, 'time must be "HH:MM", "before open" or "after close"'),
        ({"time": '"25:00"'}, 'time must be "HH:MM", "before open" or "after close"'),
        ({"time": "1400"}, 'time must be "HH:MM", "before open" or "after close"'),
        ({"time": '"14:00"', "tz": '"CT"'}, 'tz must be "ET" or "PT"'),
        ({"tz": "5"}, 'tz must be "ET" or "PT"'),
        ({"tickers": '"AVGO"'}, "tickers must be a list of symbols"),
        ({"tickers": "[1]"}, "tickers must be a list of symbols"),
        ({"confirmed": '"yes"'}, "confirmed must be true or false"),
        ({"source": "1"}, "source must be a string"),
    ],
)
def test_wrong_field_skips_only_that_entry(overrides, problem):
    ev, errs = parse_events_toml(GOOD + entry(**overrides) + GOOD2, "events.toml")
    assert [e.title for e in ev] == ["Fed rate decision + new projections", "Broadcom earnings"]
    assert errs == [f"events.toml entry 2: {problem}"]


def test_event_that_is_not_a_table_is_reported():
    assert parse_events_toml("event = [1]\n", "events.toml") == ([], ["events.toml entry 1: must be an [[event]] table"])
    assert parse_events_toml("event = 5\n", "events.toml") == ([], ["events.toml: event must be a list of [[event]] tables"])


def test_empty_text_has_no_events():
    assert parse_events_toml("", "events.toml") == ([], [])


def test_toml_syntax_error_returns_error():
    ev, errs = parse_events_toml("[[event]\n", "events.toml")
    assert ev == []
    assert len(errs) == 1 and errs[0].startswith("events.toml: ") and len(errs[0]) > len("events.toml: ")


def test_load_events_missing_file(tmp_path):
    assert load_events(tmp_path / "nope.toml", "events.toml") == ([], [])


def test_load_events_reads_file(tmp_path):
    path = tmp_path / "events.toml"
    path.write_text(GOOD + GOOD2, encoding="utf-8")
    ev, errs = load_events(path, "events.toml")
    assert errs == [] and [e.title for e in ev] == ["Fed rate decision + new projections", "Broadcom earnings"]


def test_load_events_unreadable_file_returns_error(tmp_path):
    path = tmp_path / "events.toml"
    path.write_bytes(b"\xff\xfe\x00bad")
    ev, errs = load_events(path, "events.toml")
    assert ev == [] and len(errs) == 1 and errs[0].startswith("events.toml: ")


def test_earnings_single_date_is_confirmed():
    (ev,) = earnings_events({"MU": [date(2026, 12, 16)], "AVGO": []}, {"MU": "Micron Technology", "AVGO": "Broadcom"})
    assert ev.title == "Micron Technology earnings"
    assert (ev.kind, ev.impact, ev.tickers) == ("earnings", "medium", ("MU",))
    assert ev.day == date(2026, 12, 16) and ev.time_label == ""
    assert ev.sort_key == datetime(2026, 12, 16, 0, 0, tzinfo=PT)
    assert ev.confirmed is True and ev.estimated is False and ev.source is None


def test_earnings_range_is_estimated():
    d1, d2 = date(2026, 12, 16), date(2026, 12, 21)
    (ev,) = earnings_events({"MU": [d1, d2]}, {"MU": "Micron Technology"})
    assert ev.estimated is True and ev.confirmed is False
    assert ev.title == "Micron Technology earnings"
    assert ev.day == d1


def test_manual_earnings_overrides_yfinance():
    manual, errs = parse_events_toml(GOOD2, "events.toml")
    assert errs == []
    yf = earnings_events({"AVGO": [date(2026, 12, 11)]}, {"AVGO": "Broadcom"})
    assert len(yf) == 1
    assert merge_events(manual, [], yf) == manual


def test_research_earnings_overrides_yfinance():
    research = [make(date(2026, 12, 9), "Broadcom Q4 results", "earnings", ("AVGO",))]
    yf = earnings_events({"AVGO": [date(2026, 12, 11)]}, {"AVGO": "Broadcom"})
    assert merge_events([], research, yf) == research


def test_yfinance_earnings_kept_when_no_override_applies():
    manual = [
        make(date(2026, 12, 9), "Broadcom earnings", "earnings", ("AVGO",)),
        make(date(2026, 12, 10), "Micron investor day", "company", ("MU",)),
        make(date(2026, 12, 1), "Oracle earnings", "earnings", ("ORCL",)),
    ]
    yf = earnings_events(
        {"MU": [date(2026, 12, 16)], "ORCL": [date(2026, 12, 16)], "AVGO": [date(2026, 12, 23)]},
        {"MU": "Micron Technology", "ORCL": "Oracle", "AVGO": "Broadcom"},
    )
    merged = merge_events(manual, [], yf)
    # MU: the manual event is not earnings. ORCL: 15 days apart. AVGO: 14 days apart, so dropped.
    assert merged[: len(manual)] == manual
    assert [e.title for e in merged[len(manual):]] == ["Micron Technology earnings", "Oracle earnings"]


def test_research_duplicate_of_manual_dropped():
    day = date(2026, 12, 9)
    manual = [make(day, "Fed rate decision + new projections")]
    research = [
        make(day, "FED Rate Decision, new projections!"),
        make(day + timedelta(days=1), "Fed rate decision + new projections"),
        make(day, "OpenAI developer day", "company"),
    ]
    assert merge_events(manual, research, []) == [manual[0], research[1], research[2]]


def test_upcoming_window():
    today = date(2026, 11, 19)
    last = make(today + timedelta(days=14), "last")
    first = make(today, "first")
    events = [make(today + timedelta(days=15), "late"), last, make(today - timedelta(days=1), "early"), first]
    assert upcoming(events, today) == [first, last]
    assert upcoming(events, today, days=13) == [first]


def test_upcoming_sorts_within_a_day():
    text = entry(time='"after close"', title='"c"') + entry(time='"14:00"', title='"b"') + entry(title='"a"')
    ev, errs = parse_events_toml(text + entry(time='"before open"', title='"ab"'), "events.toml")
    assert errs == []
    assert [e.title for e in upcoming(ev, date(2026, 12, 1))] == ["a", "ab", "b", "c"]


def test_seed_file_is_valid():
    ev, errs = load_events(ROOT / "events.toml", "events.toml")
    assert errs == [] and all(e.source for e in ev)
    titles = " ".join(e.title.lower() for e in ev)
    assert "fed" in titles and "jobs" in titles and "cpi" in titles
    assert any(e.day == date(2026, 12, 9) and "fed" in e.title.lower() for e in ev)
