"""The market loop (A4): a cycle refreshes the data, then runs the simulation on the fresh snapshot only; cycles
never overlap; the loop runs one every 5 minutes in a session and outlives anything a cycle raises."""

import logging
import sqlite3
import threading
from datetime import datetime, timedelta
from functools import partial

import pytest

from tests.fakes import fake_download, fake_earnings, fake_headlines, make_home_snapshot
from tracker import accounts, fetch, loop
from tracker.accounts import Bar, connect, connect_readonly, ensure_started, place_order, process_fills
from tracker.config import paths
from tracker.loop import cycle, is_due, run_forever, start
from tracker.market import ET

NOW = datetime(2026, 11, 19, 10, 5, tzinfo=ET)  # a Thursday, in the regular session
PRE_MARKET = datetime(2026, 11, 19, 8, 0, tzinfo=ET)
REFRESH_FAILED = "refresh failed, so the accounts were not updated; see logs/fetch.log"


def server_log(home) -> str:
    return (home / "logs" / "server.log").read_text(encoding="utf-8")


def failed_refresh(**kwargs):
    return False


@pytest.fixture
def opened(monkeypatch):
    """Every connection the loop opens with accounts.connect, so a test can check each one was closed."""
    connections = []
    real_connect = accounts.connect

    def connect_and_remember(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        connections.append(conn)
        return conn

    monkeypatch.setattr(accounts, "connect", connect_and_remember)
    return connections


def assert_all_closed(connections):
    assert connections
    for conn in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def hold(symbol, at):
    """An open Claude position in `symbol`, bought through the engine on a regular-session bar at `at`."""
    conn = connect()
    try:
        ensure_started(conn, at)
        place_order(
            conn, "claude", symbol=symbol, side="buy", style="trend", type="market", price=None, stop=40.0,
            target=None, expires="gtc", session_date=at.date(), reason="a held position", source="test", why=[],
            where=[], now=at,
        )
        process_fills(conn, at, {symbol: Bar(at, 50.0, 50.0, 50.0, 50.0)}, {symbol: 50.0})
        assert accounts.open_symbols(conn) == {symbol}
    finally:
        conn.close()


# --- One cycle ----------------------------------------------------------------------


def test_cycle_runs_end_to_end_with_fakes(home, opened):
    refresh = partial(
        fetch.refresh,
        download=partial(fake_download, today=NOW.date()),
        headlines_for=partial(fake_headlines, now=NOW),
        earnings_for=fake_earnings,
    )

    assert cycle(NOW, refresh=refresh) == {"ran": True, "saved": True, "message": "ok"}

    assert (paths().data / "snapshot.json").exists()
    conn = connect_readonly()
    try:
        cash = {row["name"]: row["cash"] for row in conn.execute("SELECT name, cash FROM accounts")}
    finally:
        conn.close()
    assert cash == {"rules": 100_000.0, "claude": 100_000.0}  # the fakes' bars for today stop at 8:45 ET: no fills
    assert_all_closed(opened)
    assert logging.getLogger("tracker").handlers == []


def test_cycle_passes_held_symbols_to_the_fetch(home):
    hold("GONE", datetime(2026, 11, 19, 10, 0, tzinfo=ET))  # not on the watchlist
    seen = []

    def refresh(**kwargs):
        seen.append(kwargs)
        return False

    cycle(NOW, force=True, refresh=refresh, download="the injected downloader")

    assert seen == [{"now": NOW, "force": True, "extra_symbols": ["GONE"], "download": "the injected downloader"}]


def test_failed_refresh_skips_the_simulation(home):
    assert make_home_snapshot(home, NOW - timedelta(minutes=5)) is True  # an older snapshot is on disk
    simulated = []

    result = cycle(NOW, refresh=failed_refresh, simulate=lambda *args: simulated.append(args))

    assert simulated == []
    assert result == {"ran": True, "saved": False, "message": REFRESH_FAILED}
    assert "the accounts were not updated" in server_log(home)


def test_cycle_never_raises(home, opened):
    def boom(conn, now, loaded):
        raise RuntimeError("boom")

    def broken_refresh(**kwargs):
        raise ValueError("bad settings")

    assert cycle(NOW, refresh=lambda **kwargs: True, simulate=boom) == {
        "ran": True,
        "saved": True,
        "message": "RuntimeError: boom",
    }
    assert cycle(NOW, refresh=broken_refresh) == {"ran": True, "saved": False, "message": "ValueError: bad settings"}

    logged = server_log(home)
    assert "Traceback" in logged and "RuntimeError: boom" in logged and "ValueError: bad settings" in logged
    assert_all_closed(opened)
    assert logging.getLogger("tracker").handlers == []


def test_a_corrupt_accounts_database_still_refreshes_prices(home):
    (paths().data / "accounts.db").write_bytes(b"this is not a database\n" * 100)
    seen, simulated = [], []

    def refresh(**kwargs):
        seen.append(kwargs)
        return True

    result = cycle(NOW, refresh=refresh, simulate=lambda *args: simulated.append(args))

    assert [call["extra_symbols"] for call in seen] == [[]]
    assert simulated == []
    assert result == {
        "ran": True,
        "saved": True,
        "message": "accounts database unavailable: DatabaseError: file is not a database; "
        "prices refreshed, simulation skipped",
    }
    logged = server_log(home)
    assert "Traceback" in logged and "file is not a database" in logged


def test_held_symbols_that_cannot_be_read_still_refresh_prices(home, opened, monkeypatch):
    def locked(conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(accounts, "open_symbols", locked)
    seen = []

    def refresh(**kwargs):
        seen.append(kwargs)
        return False

    result = cycle(NOW, refresh=refresh)

    assert [call["extra_symbols"] for call in seen] == [[]]
    assert result == {
        "ran": True,
        "saved": False,
        "message": f"accounts database unavailable: OperationalError: database is locked; {REFRESH_FAILED}",
    }
    assert_all_closed(opened)
    assert "database is locked" in server_log(home)


def test_overlapping_cycles_are_prevented(home):
    calls, entered, release = [], threading.Event(), threading.Event()

    def refresh_as(name, gate=None):
        def refresh(**kwargs):
            calls.append(f"{name} start")
            if gate is not None:
                entered.set()
                gate.wait(5)
            calls.append(f"{name} end")
            return False

        return refresh

    first = threading.Thread(target=cycle, kwargs={"now": NOW, "refresh": refresh_as("A", release)})
    third = threading.Thread(target=cycle, kwargs={"now": NOW, "wait": True, "refresh": refresh_as("C")})
    try:
        first.start()
        assert entered.wait(5)

        assert cycle(NOW, wait=False, refresh=refresh_as("B")) == {
            "ran": False,
            "saved": False,
            "message": "a refresh is already running",
        }
        third.start()
        third.join(0.2)
        assert third.is_alive()  # waiting for the lock, not running beside A
    finally:
        release.set()
        for thread in (first, third):
            if thread.ident is not None:  # started
                thread.join(5)
    assert not first.is_alive() and not third.is_alive()
    assert calls == ["A start", "A end", "C start", "C end"]
    assert cycle(NOW, wait=False, refresh=failed_refresh)["ran"] is True  # free again


# --- The schedule -------------------------------------------------------------------


def test_is_due():
    assert is_due(PRE_MARKET, None) is True
    assert is_due(PRE_MARKET + timedelta(minutes=4), PRE_MARKET) is False
    assert is_due(PRE_MARKET + timedelta(minutes=5), PRE_MARKET) is True
    assert is_due(datetime(2026, 11, 21, 10, 0, tzinfo=ET), None) is False  # Saturday
    assert is_due(datetime(2026, 11, 19, 20, 30, tzinfo=ET), None) is False  # after-hours have ended


def test_run_forever_survives_errors_and_stops(home):
    stop, calls = threading.Event(), []
    times = iter([PRE_MARKET, PRE_MARKET + timedelta(minutes=5)])

    def run(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("the first cycle broke")
        stop.set()
        return {"ran": True, "saved": True, "message": "ok"}

    worker = threading.Thread(
        target=run_forever, args=(stop,), kwargs={"clock": lambda: next(times), "tick_seconds": 0, "run": run}
    )
    try:
        worker.start()
        worker.join(5)
        assert not worker.is_alive()
    finally:
        stop.set()
    assert calls == [{"wait": False}, {"wait": False}]
    logged = server_log(home)
    assert "Traceback" in logged and "RuntimeError: the first cycle broke" in logged


def test_start_runs_the_loop_in_a_daemon_thread(monkeypatch):
    started = []
    monkeypatch.setattr(loop, "run_forever", lambda stop: started.append(stop))

    thread = start()
    thread.join(5)

    assert thread.daemon is True
    assert len(started) == 1 and isinstance(started[0], threading.Event) and not started[0].is_set()


def test_run_forever_skips_automatic_cycles_while_auto_refresh_is_off(home):
    """The flag is read every tick: off, no cycle starts; back on, the next tick starts one."""
    from tracker import settings

    settings.save({"auto_refresh": False})
    stop, calls, ticks = threading.Event(), [], []
    times = iter([PRE_MARKET, PRE_MARKET + timedelta(minutes=5), PRE_MARKET + timedelta(minutes=6)])

    def clock():
        ticks.append(True)
        if len(ticks) == 2:
            settings.save({"auto_refresh": True})
        return next(times)

    def run(**kwargs):
        calls.append(kwargs)
        stop.set()
        return {"ran": True, "saved": True, "message": "ok"}

    worker = threading.Thread(target=run_forever, args=(stop,), kwargs={"clock": clock, "tick_seconds": 0, "run": run})
    try:
        worker.start()
        worker.join(5)
        assert not worker.is_alive()
    finally:
        stop.set()
    assert len(ticks) == 2 and calls == [{"wait": False}], "the first tick skipped, the second ran"


def test_a_manual_cycle_runs_with_auto_refresh_off(home):
    from tracker import settings

    settings.save({"auto_refresh": False})
    seen = []
    result = cycle(NOW, force=True, refresh=lambda **kwargs: seen.append("refresh") or False)
    assert seen == ["refresh"] and result["ran"] is True
