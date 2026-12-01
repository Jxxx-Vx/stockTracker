"""Waking the PC for the market: the hours it stays awake, the task it registers, and that it is off by default."""

from datetime import datetime

import pytest

from tracker import settings, wake
from tracker.market import PT


def pt(month, day, hour, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=PT)


@pytest.mark.parametrize(("when", "awake"), [
    (pt(11, 30, 5, 59), False),   # Monday, before the wake time
    (pt(11, 30, 6, 0), True),     # the wake time
    (pt(11, 30, 9, 0), True),     # mid-session
    (pt(11, 30, 13, 14), True),   # within 15 minutes after the 1:00 PM close
    (pt(11, 30, 13, 15), False),  # done
    (pt(11, 28, 9, 0), False),    # Saturday
    (pt(11, 26, 9, 0), False),    # Thanksgiving: no session
])
def test_stays_awake_from_the_wake_time_until_after_the_close_on_trading_days(when, awake):
    assert wake.should_stay_awake(when) is awake


def test_a_research_run_keeps_it_awake_whenever_it_runs():
    assert wake.should_stay_awake(pt(11, 28, 22, 0), research_running=True)


def test_it_is_off_by_default(home):
    assert settings.load()["wake_for_market"] is False
    assert settings.validate({"wake_for_market": "yes"}) == "wake_for_market must be true or false"
    assert settings.validate({"wake_for_market": True}) is None


def test_switching_on_registers_a_waking_task_and_off_removes_it(monkeypatch):
    scripts = []
    monkeypatch.setattr(wake, "SUPPORTED", True)
    monkeypatch.setattr(wake, "_ps", lambda script: scripts.append(script) or (True, ""))
    ok, message = wake.sync_task(True)
    assert ok and message.startswith("On: the PC wakes at")
    on = scripts[-1]
    assert "-WakeToRun" in on and "'StockTracker - Wake'" in on and "--no-browser" in on
    assert "Monday,Tuesday,Wednesday,Thursday,Friday" in on
    assert "$t.Settings.WakeToRun = $true" in on, "the 6:10 research task wakes the PC too"
    ok, message = wake.sync_task(False)
    off = scripts[-1]
    assert ok and "Unregister-ScheduledTask -TaskName 'StockTracker - Wake'" in off
    assert "$t.Settings.WakeToRun = $false" in off


def test_keep_awake_only_calls_windows_when_the_state_changes(monkeypatch):
    calls = []

    class Kernel:
        @staticmethod
        def SetThreadExecutionState(flags):
            calls.append(flags)
            return 1

    class Windll:
        kernel32 = Kernel

    monkeypatch.setattr(wake, "SUPPORTED", True)
    monkeypatch.setattr(wake, "_holding", False)
    monkeypatch.setattr(wake.ctypes, "windll", Windll, raising=False)
    wake.keep_awake(True)
    wake.keep_awake(True)
    wake.keep_awake(False)
    assert calls == [0x80000001, 0x80000000]
