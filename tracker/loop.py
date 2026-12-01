"""The market loop (addendum A4): a background thread in the server that refreshes the data and then runs the
simulation, every PRICE_REFRESH_SECONDS while a session (pre-market, regular or after-hours) is open.

A cycle holds one lock for its whole run, so cycles never overlap, whether the loop or "Refresh now" started them.
The simulation runs only on a snapshot the same cycle saved, never on an older one a failed refresh left behind.
A broken accounts database skips the simulation but never stops the prices refreshing.
Nothing a cycle does crashes the server: errors go to logs/server.log, and the next cycle tries again.
The loop is the only writer of data/accounts.db; Claude's pending orders are applied inside the simulation.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone

from tracker import accounts, fetch, research, settings, wake
from tracker import simulate as simulation  # `simulate` is cycle's parameter, so the module goes by another name
from tracker.config import PRICE_REFRESH_SECONDS, paths
from tracker.market import session_at
from tracker.snapshot import load_snapshot

log = logging.getLogger(__name__)

LOG_FILE = "server.log"
LOGGED_PACKAGE = "tracker"  # every tracker module's records, the simulation's warnings included
ALREADY_RUNNING = "a refresh is already running"
REFRESH_FAILED = f"refresh failed, so the accounts were not updated; see logs/{fetch.LOG_FILE}"
SIMULATION_SKIPPED = "prices refreshed, simulation skipped"

_cycle_lock = threading.Lock()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# --- logs/server.log ----------------------------------------------------------------


class _SharedLogFile:
    """One handler on logs/server.log, attached to the tracker's logger while any thread is logging through it.

    Every thread shares the one handler, so the process holds a single handle on the file and writes each record
    once. A log file that cannot be opened is skipped (records fall back to stderr) rather than raised.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._users = 0
        self._handler: logging.Handler | None = None
        self._previous_level = logging.NOTSET

    def attach(self) -> None:
        with self._lock:
            self._users += 1
            if self._users > 1:
                return
            try:
                self._handler = logging.FileHandler(paths().logs / LOG_FILE, encoding="utf-8")
            except OSError:
                return
            self._handler.setFormatter(logging.Formatter(fetch.LOG_FORMAT))
            logger = logging.getLogger(LOGGED_PACKAGE)
            self._previous_level = logger.level
            logger.setLevel(logging.INFO)
            logger.addHandler(self._handler)

    def detach(self) -> None:
        with self._lock:
            self._users -= 1
            if self._users > 0 or self._handler is None:
                return
            logger = logging.getLogger(LOGGED_PACKAGE)
            logger.removeHandler(self._handler)
            logger.setLevel(self._previous_level)
            self._handler.close()
            self._handler = None


_server_log = _SharedLogFile()


@contextmanager
def server_logging() -> Iterator[None]:
    """Send the tracker's log records to logs/server.log while the block runs; safe from any thread, and nested.

    During a cycle that includes the refresh's records, which also keep going to logs/fetch.log.
    """
    _server_log.attach()
    try:
        yield
    finally:
        _server_log.detach()


# --- One cycle ----------------------------------------------------------------------


def cycle(
    now: datetime | None = None,
    *,
    force: bool = False,
    wait: bool = True,
    refresh: Callable[..., bool] = fetch.refresh,
    simulate: Callable[..., None] = simulation.run_from_snapshot,
    **deps,
) -> dict:
    """One cycle: refresh the data, fetching the held symbols too, then update both accounts. Never raises.

    When the accounts database can't be opened or read, the prices are still refreshed (without the held symbols)
    and only the simulation is skipped.

    The cycle lock is held throughout. When another cycle holds it, `wait` says whether to wait for that one to
    finish and then run, or to return at once without running. `now` defaults to when the cycle starts; `force`
    skips the headline cache; `deps` go to `refresh`.
    Returns {"ran", "saved", "message"}, the message being "ok", why the accounts were left alone, or the error.
    """
    if not _cycle_lock.acquire(blocking=wait):
        return {"ran": False, "saved": False, "message": ALREADY_RUNNING}
    try:
        with server_logging():
            return _run_cycle(now or _utc_now(), force, refresh, simulate, deps)
    finally:
        _cycle_lock.release()


def _open_accounts() -> tuple[sqlite3.Connection | None, list[str], str | None]:
    """The writer connection and the symbols held in either account, with None for why not.

    When the database can't be opened or read, the error is logged and this is (None, [], why): the dashboard is
    still useful without the accounts, so a broken database never stops the prices refreshing.
    """
    conn = None
    try:
        conn = accounts.connect()
        return conn, sorted(accounts.open_symbols(conn)), None
    except Exception as exc:
        if conn is not None:
            conn.close()
        log.exception("cycle: the accounts database is unavailable; refreshing prices without it")
        return None, [], f"accounts database unavailable: {type(exc).__name__}: {exc}"


def _run_cycle(now: datetime, force: bool, refresh: Callable, simulate: Callable, deps: dict) -> dict:
    """The cycle's steps, under the lock; an error is logged with its traceback and returned."""
    saved = False
    try:
        conn, held, unavailable = _open_accounts()  # held: positions in removed tickers still need prices
        with closing(conn) if conn is not None else nullcontext():
            saved = bool(refresh(now=now, force=force, extra_symbols=held, **deps))
            if unavailable is not None:
                message = f"{unavailable}; {SIMULATION_SKIPPED if saved else REFRESH_FAILED}"
            elif not saved:  # the snapshot on disk is an older one: its bars would judge fills and closes wrongly
                message = REFRESH_FAILED
            else:
                simulate(conn, now, load_snapshot(paths().data))
                message = "ok"
    except Exception as exc:
        log.exception("cycle failed; the next one tries again")
        return {"ran": True, "saved": saved, "message": f"{type(exc).__name__}: {exc}"}
    if message == "ok":
        log.info("cycle: snapshot saved and the accounts updated")
    else:
        log.warning("cycle: %s", message)
    return {"ran": True, "saved": saved, "message": message}


# --- The schedule -------------------------------------------------------------------


def is_due(now: datetime, last_started: datetime | None) -> bool:
    """True in a session once PRICE_REFRESH_SECONDS have passed since the last cycle started, or none has."""
    if session_at(now) == "closed":
        return False
    return last_started is None or (now - last_started).total_seconds() >= PRICE_REFRESH_SECONDS


def run_forever(
    stop: threading.Event,
    *,
    clock: Callable[[], datetime] = _utc_now,
    tick_seconds: float = 30,
    run: Callable[..., dict] = cycle,
) -> None:
    """Every `tick_seconds` until `stop` is set, start a cycle if one is due.

    Outside the sessions that only checks whether one has started. While auto refresh is off (data/settings.json,
    read every tick) no cycle starts here; "Refresh now" still runs one. A cycle already running (a "Refresh now")
    makes this one skip rather than wait. Anything `run` raises is logged, and the next cycle tries again.
    """
    last_started = None
    while not stop.is_set():
        try:
            now = clock()
            chosen = settings.load()
            _hold_awake(chosen, now)
            if chosen["auto_refresh"] and is_due(now, last_started):
                last_started = now
                run(wait=False)
        except Exception:
            with server_logging():
                log.exception("the market loop's cycle raised; the next one tries again")
        stop.wait(tick_seconds)


def _hold_awake(chosen: dict, now: datetime) -> None:
    """With "Wake the PC for the market" on, keep Windows awake through the market hours and any research run;
    otherwise let it sleep. Called on the loop's own thread, which lives as long as the server, as Windows needs."""
    try:
        on = chosen.get("wake_for_market", False) and wake.should_stay_awake(
            now, research.is_running(paths().data, now))
        wake.keep_awake(bool(on))
    except Exception:
        with server_logging():
            log.exception("wake: couldn't change the keep-awake state")


def start() -> threading.Thread:
    """The market loop, running in a daemon thread so it ends with the server."""
    thread = threading.Thread(target=run_forever, args=(threading.Event(),), name="market-loop", daemon=True)
    thread.start()
    return thread
