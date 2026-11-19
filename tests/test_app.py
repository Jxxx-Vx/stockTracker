import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.fakes import make_home_snapshot
from tracker import research
from tracker.market import PT
from tracker.snapshot import write_fetch_status

ROOT = Path(__file__).resolve().parent.parent

# Streamlit 1.46 itself calls an Altair 5.5 API that Altair has deprecated; the app's own code does not.
pytestmark = pytest.mark.filterwarnings(r"ignore:\s*Deprecated since `altair=5.5.0`. Use altair.theme instead")

HEADINGS = ["Trend picks", "Day-trade picks", "Claude's take", "Coming up", "Rest of watchlist"]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("STOCKTRACKER_OFFLINE", "1")


def run_app():
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception
    return at


def markdown_text(at) -> str:
    return " ".join(m.value for m in at.markdown)


def button(at, label):
    return next(b for b in at.button if b.label == label)


def rewrite_meta(home, **changes):
    path = home / "data" / "snapshot.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | changes), encoding="utf-8")


def write_research_status(home, **status):
    (home / "data" / research.STATUS_FILE).write_text(json.dumps(status), encoding="utf-8")


def test_app_renders_sections(home):
    make_home_snapshot(home, now=datetime.now(PT))
    at = run_app()
    text = markdown_text(at)
    for heading in HEADINGS:
        assert heading in text
    assert "UPCO" in text
    assert [b.label for b in at.button] == ["Refresh now", "Refresh analysis"]
    assert "No analysis yet. Press Refresh analysis." in [i.value for i in at.info]


def test_app_no_snapshot_with_failed_fetch(home):
    (home / "data").mkdir()
    write_fetch_status(home / "data", False, "Yahoo didn't respond: timed out", datetime.now(PT))
    at = run_app()
    assert any("No data yet" in i.value for i in at.info)
    assert any("Yahoo didn't respond" in w.value for w in at.warning)


def test_app_disables_research_button_while_running(home):
    make_home_snapshot(home, now=datetime.now(PT))
    assert research.acquire_lock(home / "data" / research.LOCK_FILE, datetime.now(PT))
    at = run_app()
    # AppTest's Button has no `disabled` attribute of its own; the flag is on the element's proto.
    assert button(at, "Refresh analysis").proto.disabled
    assert not button(at, "Refresh now").proto.disabled
    assert any("Research running since" in c.value for c in at.caption)


def test_app_enables_research_button_when_status_says_running_without_a_lock(home):
    make_home_snapshot(home, now=datetime.now(PT))
    write_research_status(home, state="running", started_at=(datetime.now(PT) - timedelta(hours=3)).isoformat())
    at = run_app()
    assert not button(at, "Refresh analysis").proto.disabled
    assert not any("Research running since" in c.value for c in at.caption)


def test_app_analysis_stale_warning(home):
    make_home_snapshot(home, now=datetime.now(PT))
    (home / "analysis.md").write_text("## Big picture\n\nRates are the story.", encoding="utf-8")
    finished = datetime.now(PT) - timedelta(hours=30)
    write_research_status(home, state="done", finished_at=finished.isoformat(), duration_seconds=420)
    at = run_app()
    assert "This analysis is from yesterday. The numbers have moved since." in [w.value for w in at.warning]
    assert "Updated 1d ago · last run took 7 min" in [c.value for c in at.caption]
    assert "Rates are the story." in markdown_text(at)


def test_app_shows_failed_research_run(home):
    make_home_snapshot(home, now=datetime.now(PT))
    write_research_status(
        home, state="failed", finished_at=datetime.now(PT).isoformat(), message="claude failed (exit code 1)"
    )
    at = run_app()
    assert [e.value for e in at.error] == ["claude failed (exit code 1)"]


def test_app_shows_events(home):
    now = datetime.now(PT)
    make_home_snapshot(home, now=now)
    day = now.date() + timedelta(days=2)
    (home / "events.toml").write_text(
        f'[[event]]\ndate = {day.isoformat()}\ntime = "08:30"\ntz = "ET"\ntitle = "November jobs report"\n'
        f'kind = "macro"\nimpact = "high"\nconfirmed = true\n\n'
        f'[[event]]\ndate = {day.isoformat()}\ntime = "after close"\ntitle = "Upco earnings"\n'
        f'kind = "earnings"\nimpact = "medium"\ntickers = ["UPCO"]\nconfirmed = true\n',
        encoding="utf-8",
    )
    lines = [m.value for m in run_app().markdown]
    label = f"{day:%a %b} {day.day}"
    assert f"{label} · 5:30 AM · November jobs report · macro · high" in lines
    assert f"{label} · after close · Upco earnings · UPCO · confirmed" in lines


def test_app_shows_events_error(home):
    make_home_snapshot(home, now=datetime.now(PT))
    (home / "events.toml").write_text(
        '[[event]]\ntitle = "No date"\nkind = "macro"\nimpact = "high"\n', encoding="utf-8"
    )
    at = run_app()
    assert any("events.toml entry" in c.value for c in at.caption)


def test_app_closed_session_labels_last_session(home):
    make_home_snapshot(home, now=datetime.now(PT))
    rewrite_meta(home, session="closed", session_date="2026-11-20")
    at = run_app()
    assert "From Fri Nov 20 session" in [c.value for c in at.caption]


def test_app_shows_config_error(home):
    watchlist = home / "watchlist.toml"
    text = watchlist.read_text(encoding="utf-8")
    assert 'kind = "leveraged"' in text
    watchlist.write_text(text.replace('kind = "leveraged"', 'kind = "crypto"'), encoding="utf-8")
    at = run_app()
    assert len(at.error) == 1
    assert "kind" in at.error[0].value


def test_app_shows_snapshot_errors_near_the_picks(home):
    make_home_snapshot(home, now=datetime.now(PT))
    rewrite_meta(home, errors=["GOOGL: no daily prices from Yahoo"])
    at = run_app()
    assert any("GOOGL: no daily prices from Yahoo" in c.value for c in at.caption)


def test_app_rest_of_watchlist_says_what_a_leveraged_ticker_tracks(home):
    make_home_snapshot(home, now=datetime.now(PT))
    rewrite_meta(home, trend_picks=[], day_picks=[])
    at = run_app()
    labels = [e.label for e in at.expander]
    assert [label.split()[0] for label in labels] == ["UPCO", "DOWNCO", "NEWCO", "LEVX"]
    assert labels[2].endswith("· too new to rank")
    assert labels[3].endswith("· day-trade only (2× silver)")
    captions = [c.value for c in at.caption]
    assert "No stock on your list passes the trend filter today." in captions
    assert "Nothing on your list is moving much today." in captions


def test_app_offline_never_fetches(home, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("fetch.refresh was called while offline")

    monkeypatch.setattr("tracker.fetch.refresh", forbidden)
    at = run_app()  # there is no snapshot, so online this page load would fetch
    button(at, "Refresh now").click().run()
    assert not at.exception


def test_app_fetches_on_load_when_there_is_no_snapshot(home, monkeypatch):
    calls = []
    monkeypatch.setenv("STOCKTRACKER_OFFLINE", "0")
    monkeypatch.setattr("tracker.fetch.refresh", lambda **kwargs: calls.append(kwargs) or False)
    run_app()
    assert calls == [{"force": False}]
