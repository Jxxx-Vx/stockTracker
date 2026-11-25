"""Logon catch-up research and opening the page once the server answers (addendum A20)."""

import json
import os
from datetime import date, datetime

import pytest

from tracker import research, startup
from tracker.config import ROOT
from tracker.market import PT
from tracker.startup import CATCH_UP_FILE, catch_up, last_scheduled_run, open_when_ready, research_due


@pytest.fixture(autouse=True)
def provider_ready(monkeypatch):
    """The catch-up tests are about timing, not about what is installed: the research provider counts as usable
    here, so they pass on a machine without Claude Code or any API key."""
    from tracker import providers
    monkeypatch.setattr(providers, "usable", lambda provider_id, keys=None, which=None: (True, ""))


def test_catch_up_skips_when_the_provider_is_not_usable(home, monkeypatch):
    from tracker import providers
    monkeypatch.setattr(providers, "usable", lambda provider_id, keys=None, which=None: (False, "no key"))
    assert catch_up(datetime(2026, 11, 23, 8, 0, tzinfo=PT)).startswith("skipped:")


def at(d, h, m):
    return datetime(2026, 11, d, h, m, tzinfo=PT)


def test_last_scheduled_run():
    assert last_scheduled_run(at(19, 9, 0)) == at(19, 6, 10)
    assert last_scheduled_run(at(20, 5, 30)) == at(19, 6, 10)  # before 6:10
    assert last_scheduled_run(at(21, 10, 0)) == at(20, 6, 10)  # Saturday
    assert last_scheduled_run(at(26, 9, 0)) == at(25, 6, 10)  # Thanksgiving
    assert last_scheduled_run(at(23, 7, 0)) == at(23, 6, 10)  # Monday
    assert last_scheduled_run(at(19, 6, 10)) == at(19, 6, 10)  # at 6:10 exactly


def test_weekend():
    assert research_due(at(21, 10, 0), at(20, 6, 41), running=False, caught_up_on=None)[0] is False
    assert research_due(at(21, 10, 0), at(19, 6, 40), running=False, caught_up_on=None) == (
        True, "no research run has finished since Fri Nov 20 6:10 AM PT")


def test_holiday():
    assert research_due(at(26, 9, 0), at(25, 6, 35), running=False, caught_up_on=None)[0] is False


def test_before_six_ten():
    assert research_due(at(20, 5, 30), at(19, 6, 35), running=False, caught_up_on=None)[0] is False
    assert research_due(at(20, 5, 30), at(18, 6, 35), running=False, caught_up_on=None)[0] is True


def test_already_done_today():
    assert research_due(at(19, 9, 0), at(19, 6, 42), running=False, caught_up_on=None) == (
        False, "research is up to date (last finished Thu Nov 19 6:42 AM PT)")
    assert research_due(at(19, 9, 0), at(18, 18, 0), running=False, caught_up_on=None)[0] is True


def test_lock_held():
    assert research_due(at(19, 9, 0), None, running=True, caught_up_on=None) == (
        False, "a research run is already running")


def test_at_most_once_a_day():
    assert research_due(at(19, 9, 0), None, running=False, caught_up_on=date(2026, 11, 19)) == (
        False, "already caught up once today")
    assert research_due(at(19, 9, 0), None, running=False, caught_up_on=date(2026, 11, 18))[0] is True


def test_never_run_is_due():
    assert research_due(at(19, 9, 0), None, running=False, caught_up_on=None)[0] is True


def _server_log(home):
    return (home / "logs" / "server.log").read_text(encoding="utf-8")


@pytest.mark.launches
def test_catch_up_launches_once(home, monkeypatch):
    launched = []
    monkeypatch.setattr(startup, "launch_research", lambda **kwargs: launched.append(kwargs))
    assert catch_up(at(19, 9, 0)) == "launched: no research run has finished since Thu Nov 19 6:10 AM PT"
    assert launched == [{"session": "catch-up"}]  # the journal records the run as a catch-up
    assert (home / "data" / CATCH_UP_FILE).read_text(encoding="utf-8") == "2026-11-19"
    assert catch_up(at(19, 9, 5)) == "not due: already caught up once today"
    assert len(launched) == 1
    logged = _server_log(home)
    assert "catch-up research: launched: no research run has finished since Thu Nov 19 6:10 AM PT" in logged
    assert "catch-up research: not due: already caught up once today" in logged


@pytest.mark.launches
def test_catch_up_writes_the_date_before_launching(home, monkeypatch):
    seen = []
    monkeypatch.setattr(startup, "launch_research", lambda **kwargs: seen.append((home / "data" / CATCH_UP_FILE).exists()))
    catch_up(at(19, 9, 0))
    assert seen == [True]


def test_catch_up_respects_the_lock_and_status(home):
    data = home / "data"
    data.mkdir(exist_ok=True)
    lock = data / research.LOCK_FILE
    lock.write_text("", encoding="utf-8")
    fresh = at(19, 8, 55).timestamp()
    os.utime(lock, (fresh, fresh))
    assert catch_up(at(19, 9, 0)) == "not due: a research run is already running"
    lock.unlink()
    (data / research.STATUS_FILE).write_text(
        json.dumps({"state": "done", "finished_at": at(19, 6, 42).isoformat()}), encoding="utf-8")
    assert catch_up(at(19, 9, 0)) == "not due: research is up to date (last finished Thu Nov 19 6:42 AM PT)"
    assert not (data / CATCH_UP_FILE).exists()


def test_catch_up_counts_a_failed_run_as_finished(home):
    (home / "data").mkdir(exist_ok=True)
    (home / "data" / research.STATUS_FILE).write_text(
        json.dumps({"state": "failed", "finished_at": at(19, 6, 12).isoformat()}), encoding="utf-8")
    assert catch_up(at(19, 9, 0)).startswith("not due: research is up to date")


def test_catch_up_never_raises(home, monkeypatch):
    def broken(data_dir):
        raise OSError("disk gone")

    monkeypatch.setattr(research, "read_status", broken)
    result = catch_up(at(19, 9, 0))
    assert result == "failed: OSError: disk gone"
    assert "catch-up research: failed: OSError: disk gone" in _server_log(home)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.mark.launches
def test_open_when_ready_waits_for_the_server(home, monkeypatch):
    opened, replies, clock = [], iter([False, False, True]), FakeClock()
    monkeypatch.setattr(startup, "open_url", lambda url: opened.append(url))
    assert open_when_ready(answers=lambda: next(replies), clock=clock, sleep=clock.sleep) is True
    assert opened == ["http://127.0.0.1:8501/?launched"]
    assert clock.now == 1.0  # two polls of 0.5 s
    assert "opened http://127.0.0.1:8501/ in the browser" in _server_log(home)


def test_open_when_ready_gives_up(home):
    clock = FakeClock()
    assert open_when_ready(answers=lambda: False, clock=clock, sleep=clock.sleep) is False
    assert clock.now >= 60
    assert "the page did not answer within 60 s; not opening the browser" in _server_log(home)


def test_server_answers_is_false_when_nothing_listens():
    assert startup.server_answers("http://127.0.0.1:9/", timeout=0.5) is False


def test_start_runs_neither_or_both(monkeypatch):
    done = []
    monkeypatch.setattr(startup, "catch_up", lambda: done.append("catch-up"))
    monkeypatch.setattr(startup, "open_when_ready", lambda: done.append("browser"))
    assert startup.start(browser=False, catch_up_research=False) is None
    thread = startup.start(browser=True, catch_up_research=True)
    assert thread.daemon
    thread.join(5)
    assert done == ["catch-up", "browser"]
    done.clear()
    startup.start(browser=True, catch_up_research=False).join(5)
    assert done == ["browser"]


def test_app_task_arguments_match():
    text = (ROOT / "scripts" / "setup_tasks.ps1").read_text(encoding="utf-8")
    assert "'\"{0}\" server-console server.py' -f $Launcher" in text and "--no-browser" not in text
    assert "--no-loop" not in text
    assert "opens the page once it answers" in text


def test_catch_up_is_skipped_when_auto_research_is_off(home):
    from tracker import settings

    settings.save({"auto_research": False})
    assert catch_up(at(19, 9, 0)) == "skipped: auto research is off"
    assert not (home / "data" / CATCH_UP_FILE).exists()
    assert "catch-up research: skipped: auto research is off" in _server_log(home)
