"""What the server does once at start (addendum A20, "Catch-up at logon"), on a background thread:

1. catch up the morning research: start a run if none has finished since the most recent weekday 6:10 AM PT,
   at most once a day, unless auto research is off (data/settings.json) or the chosen research provider isn't
   usable (Claude Code not installed, or no API key; tracker.providers); the research lock keeps it from
   overlapping the 6:10 task;
2. open the page in the default browser once the server answers; the tab closes itself if the tracker is
   already open in another tab (web/js/singletab.js).

Neither ever stops the server: every outcome, failures included, is logged to logs/server.log.
`launch_research` and `open_url` are looked up when they're called, so tests replace them.
"""

import logging
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from tracker import loop, providers, research, settings
from tracker.config import BROWSER_WAIT_SECONDS, RESEARCH_SCHEDULE_PT, SERVER_HOST, SERVER_PORT, paths
from tracker.market import PT, format_pt_time, is_trading_day, previous_trading_day
from tracker.snapshot import atomic_write_text

log = logging.getLogger(__name__)  # under "tracker", so loop.server_logging() sends it to logs/server.log

PAGE_URL = f"http://{SERVER_HOST}:{SERVER_PORT}/"
# The page the server opens: ?launched makes it close itself if the tracker is already open in another tab.
LAUNCH_URL = f"{PAGE_URL}?launched"
CATCH_UP_FILE = "research_catch_up.txt"  # in the data folder: the PT date of the last catch-up launch
launch_research = research.launch_background
open_url = webbrowser.open


def _pt_moment(d: datetime) -> str:
    """For example "Thu Nov 19 6:42 AM PT"."""
    d = d.astimezone(PT)
    return f"{d:%a %b} {d.day} {format_pt_time(d)} PT"


def last_scheduled_run(now: datetime) -> datetime:
    """RESEARCH_SCHEDULE_PT on the latest trading day whose scheduled time is at or before `now` (aware, PT).
    Weekends and NYSE holidays are skipped, as the scheduled task skips them."""
    now = now.astimezone(PT)
    day = now.date()
    if not is_trading_day(day) or datetime.combine(day, RESEARCH_SCHEDULE_PT, tzinfo=PT) > now:
        day = previous_trading_day(day)
    return datetime.combine(day, RESEARCH_SCHEDULE_PT, tzinfo=PT)


def research_due(
    now: datetime, finished_at: datetime | None, *, running: bool, caught_up_on: date | None
) -> tuple[bool, str]:
    """Whether to start a catch-up run, and why. A run counts as finished whether it succeeded or failed, so a
    failing run isn't retried at every restart."""
    if running:
        return False, "a research run is already running"
    if caught_up_on == now.astimezone(PT).date():
        return False, "already caught up once today"
    scheduled = last_scheduled_run(now)
    if finished_at is not None and finished_at >= scheduled:
        return False, f"research is up to date (last finished {_pt_moment(finished_at)})"
    return True, f"no research run has finished since {_pt_moment(scheduled)}"


def _caught_up_on(path: Path) -> date | None:
    """The date in CATCH_UP_FILE; None when there's no file or no date in it."""
    try:
        return date.fromisoformat(path.read_text(encoding="utf-8").strip())
    except (FileNotFoundError, ValueError):
        return None


def catch_up(now: datetime | None = None) -> str:
    """Start a research run in the background if one is due (see `research_due`); never raises."""
    try:
        now = now or datetime.now(PT)
        data = paths().data
        provider = settings.research_provider()
        ready, why = providers.usable(provider)
        if not ready:
            result = f"skipped: {providers.provider_label(provider)} isn't usable: {why} (research is optional)"
            with loop.server_logging():
                log.info("catch-up research: %s", result)
            return result
        if not settings.load()["auto_research"]:
            result = "skipped: auto research is off"
            with loop.server_logging():
                log.info("catch-up research: %s", result)
            return result
        finished = research.read_status(data)["finished_at"]
        due, reason = research_due(
            now,
            datetime.fromisoformat(finished) if finished else None,
            running=research.is_running(data, now),
            caught_up_on=_caught_up_on(data / CATCH_UP_FILE),
        )
        if due:
            # Written first: should the launch hang or crash the server, the next start still won't launch again.
            atomic_write_text(data / CATCH_UP_FILE, now.astimezone(PT).date().isoformat())
            launch_research(session="catch-up")
            result = f"launched: {reason}"
        else:
            result = f"not due: {reason}"
        failed = False
    except Exception as exc:
        result, failed = f"failed: {type(exc).__name__}: {exc}", True
    with loop.server_logging():
        log.log(logging.ERROR if failed else logging.INFO, "catch-up research: %s", result, exc_info=failed)
    return result


def server_answers(url: str = PAGE_URL, timeout: float = 2.0) -> bool:
    """True when a GET of the page returns HTTP 200; False on any error. Proxies are bypassed: the page is local."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return response.status == 200
    except Exception:
        return False


def open_when_ready(
    *,
    answers: Callable[[], bool] = server_answers,
    wait_seconds: float = BROWSER_WAIT_SECONDS,
    poll_seconds: float = 0.5,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Open the page in the default browser once the server answers; False if it doesn't within `wait_seconds`."""
    deadline = clock() + wait_seconds
    while not answers():
        if clock() >= deadline:
            with loop.server_logging():
                log.warning("the page did not answer within %g s; not opening the browser", wait_seconds)
            return False
        sleep(poll_seconds)
    open_url(LAUNCH_URL)
    with loop.server_logging():
        log.info("opened %s in the browser", PAGE_URL)
    return True


def _run(browser: bool, catch_up_research: bool) -> None:
    try:
        if settings.load()["wake_for_market"]:
            from tracker import wake
            ok, message = wake.sync_task(True)
            with loop.server_logging():
                log.info("wake at start: %s", message)
    except Exception:
        with loop.server_logging():
            log.exception("wake at start failed")
    if catch_up_research:
        catch_up()  # first: it takes a moment, and the page then shows the run as running
    if browser:
        try:
            open_when_ready()
        except Exception:
            with loop.server_logging():
                log.exception("opening the browser failed")


def start(*, browser: bool, catch_up_research: bool) -> threading.Thread | None:
    """Run the catch-up and/or open the browser on a daemon thread; None when there's nothing to do."""
    if not (browser or catch_up_research):
        return None
    thread = threading.Thread(target=_run, args=(browser, catch_up_research), name="startup", daemon=True)
    thread.start()
    return thread
