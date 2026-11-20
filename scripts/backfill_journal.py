"""Fill the research journal (data/journal/) with the runs made before it existed, from what they left behind.

    python scripts/backfill_journal.py             # the home: STOCKTRACKER_HOME, else the project folder
    python scripts/backfill_journal.py --dry-run   # say what it would add, write nothing

Nothing is made up. Each research log (logs/research-YYYYMMDD-HHMM.log) ends with the run's status: its times,
model, cost, message and what became of its orders. The analysis a finished run wrote isn't in its own log, but
the next run's prompt quotes it whole between <previous_analysis> tags, so a run's analysis is taken from the
next log that has a prompt. The newest finished run's analysis is analysis.md itself, used only when
data/research_status.json names that same run. A finished run whose analysis can't be found that way is left
out, and the script says so.

Also from real records only:
- the market mood: the first line of the prompt's snapshot ("Market: Risk-off · …"), when it has one;
- the session: "catch-up" when logs/server.log shows the logon catch-up launching it, "morning" when
  logs/research-task.log shows the 6:10 task starting it; otherwise unknown;
- the orders: those the loop placed for the run, from accounts.db (their source names the run's start time),
  with the accepted and dropped counts from the log.

It can run any number of times: a run already in the journal (by its start time) is skipped. A failed run gets a
short entry with its message.
"""

import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tracker import journal  # noqa: E402
from tracker.accounts import DB_FILE, connect_readonly  # noqa: E402
from tracker.config import paths  # noqa: E402
from tracker.market import ET, PT  # noqa: E402
from tracker.orders import ACCOUNT  # noqa: E402
from tracker.research import STATUS_FILE  # noqa: E402

LOG_GLOB = "research-*.log"
LOG_NAME = re.compile(r"research-\d{8}-\d{4}\.log")
SECTION = re.compile(r"^===== (.+) =====$", re.MULTILINE)
PREVIOUS = re.compile(r"<previous_analysis>\n(.*?)\n</previous_analysis>", re.DOTALL)
SNAPSHOT = re.compile(r"<snapshot>\n([^\n]*)")
NO_ANALYSIS_YET = "(none yet"
SERVER_LOG = "server.log"
TASK_LOG = "research-task.log"
CATCH_UP_LAUNCH = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ .*catch-up research: launched", re.MULTILINE)
TASK_START = re.compile(r"^=== started (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} [+-]\d{4}) ===$", re.MULTILINE)
TASK_NOT_RUN = ("already running", "skipping")
# How soon after a launch line a run must start to be that launch's run.
LAUNCH_WITHIN = timedelta(seconds=90)


def sections(text: str) -> list[tuple[str, str]]:
    """A research log as (title, body) pairs, in order."""
    marks = list(SECTION.finditer(text))
    return [
        (mark.group(1), text[mark.end():marks[i + 1].start() if i + 1 < len(marks) else len(text)].strip("\n"))
        for i, mark in enumerate(marks)
    ]


def read_log(path: Path) -> dict | None:
    """What a research log holds: its final status, the analysis its prompt quoted (None when there was none),
    whether it has a prompt at all, and the mood line. None for a log without a status (a skipped run)."""
    parts = sections(path.read_text(encoding="utf-8", errors="replace"))
    results = [body for title, body in parts if title == "result"]
    if not results:
        return None
    try:
        status = json.loads(results[-1])
    except ValueError:
        return None
    if not isinstance(status, dict) or not status.get("started_at"):
        return None
    prompt = next((body for title, body in parts if title == "prompt"), None)
    quoted = PREVIOUS.search(prompt or "")
    previous = quoted.group(1).strip() if quoted else None
    if previous is not None and previous.startswith(NO_ANALYSIS_YET):
        previous = None
    snapshot = SNAPSHOT.search(prompt or "")
    return {
        "log": path,
        "status": status,
        "has_prompt": prompt is not None,
        "previous_analysis": previous,
        "mood": journal.mood_from_line(snapshot.group(1)) if snapshot else None,
    }


def _launches(logs: Path) -> tuple[list[datetime], list[datetime]]:
    """When the logon catch-up launched a run (server.log, local time) and when the 6:10 task started one that
    went ahead (research-task.log)."""
    catch_ups, mornings = [], []
    server_log = logs / SERVER_LOG
    if server_log.exists():
        for found in CATCH_UP_LAUNCH.finditer(server_log.read_text(encoding="utf-8", errors="replace")):
            catch_ups.append(datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=PT))
    task_log = logs / TASK_LOG
    if task_log.exists():
        text = task_log.read_text(encoding="utf-8", errors="replace")
        marks = list(TASK_START.finditer(text))
        for i, mark in enumerate(marks):
            said = text[mark.end():marks[i + 1].start() if i + 1 < len(marks) else len(text)]
            if not any(word in said for word in TASK_NOT_RUN):
                mornings.append(datetime.strptime(mark.group(1), "%Y-%m-%d %H:%M:%S %z"))
    return catch_ups, mornings


def session_of(started_at: str, catch_ups: list[datetime], mornings: list[datetime]) -> str | None:
    started = datetime.fromisoformat(started_at)
    if any(timedelta(0) <= started - launch <= LAUNCH_WITHIN for launch in catch_ups):
        return "catch-up"
    if any(timedelta(0) <= started - launch <= LAUNCH_WITHIN for launch in mornings):
        return "morning"
    return None


def placed_orders(data: Path, started_at: str) -> list[dict]:
    """The Claude account's orders the loop placed from the run that started at `started_at`, in the orders
    file's shape; [] when the database is missing or can't be read."""
    source = f"research {datetime.fromisoformat(started_at).astimezone(ET).isoformat(timespec='seconds')}"
    try:
        conn = connect_readonly(data / DB_FILE)
    except Exception:
        return []
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT symbol, side, style, type, price, stop, target, expires, reason FROM orders "
            "WHERE account = ? AND source = ? ORDER BY id",
            (ACCOUNT, source),
        ).fetchall()
    except Exception:
        return []
    finally:
        conn.close()
    return [
        {"symbol": r[0], "action": r[1], "style": r[2] or None, "order": r[3], "price": r[4], "stop": r[5],
         "target": r[6], "expires": r[7], "reason": r[8]}
        for r in rows
    ]


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (FileNotFoundError, UnicodeDecodeError):
        return None


def _latest_status(data: Path) -> dict | None:
    try:
        status = json.loads((data / STATUS_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return status if isinstance(status, dict) and status.get("started_at") else None


def _same_moment(a: str | None, b: str | None) -> bool:
    try:
        return datetime.fromisoformat(a) == datetime.fromisoformat(b)
    except (TypeError, ValueError):
        return False


def plan(home: Path | None = None) -> tuple[list[dict], list[str]]:
    """The entries the records support, oldest first, and a line for each run left out and why."""
    p = paths()
    home = home or p.home
    data, logs = home / "data", home / "logs"
    runs = [run for path in sorted(logs.glob(LOG_GLOB)) if LOG_NAME.fullmatch(path.name) and (run := read_log(path))]
    runs.sort(key=lambda run: datetime.fromisoformat(run["status"]["started_at"]))
    latest = _latest_status(data)
    if latest and not any(_same_moment(run["status"]["started_at"], latest["started_at"]) for run in runs):
        runs.append({"log": None, "status": latest, "has_prompt": False, "previous_analysis": None, "mood": None})
    current = _read_text(home / "analysis.md")
    catch_ups, mornings = _launches(logs)
    entries, skipped = [], []
    for i, run in enumerate(runs):
        status = run["status"]
        name = run["log"].name if run["log"] else STATUS_FILE
        analysis = None
        if status.get("state") == "done":
            later = next((other for other in runs[i + 1:] if other["has_prompt"]), None)
            if later is not None:
                analysis = later["previous_analysis"]
            elif latest and _same_moment(latest["started_at"], status["started_at"]) and latest.get("state") == "done":
                analysis = current
            if not analysis:
                skipped.append(f"{name}: finished, but its analysis isn't in a later log or analysis.md")
                continue
        elif status.get("state") != "failed":
            skipped.append(f"{name}: state {status.get('state')!r}, not a finished or failed run")
            continue
        entry = journal.build_entry(
            status,
            analysis=analysis,
            handed=placed_orders(data, status["started_at"]),
            mood=run["mood"],
            session=session_of(status["started_at"], catch_ups, mornings),
            source="backfill",
        )
        entries.append(entry)
    return entries, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Add the research runs made before the journal existed.")
    parser.add_argument("--dry-run", action="store_true", help="say what would be added, write nothing")
    args = parser.parse_args(argv)
    data = paths().data
    entries, skipped = plan()
    added = 0
    for entry in entries:
        when = datetime.fromisoformat(entry["started_at"]).astimezone(PT)
        line = (f"{when:%a %b %d %I:%M %p} PT · {entry['state']} · {entry.get('model')} · "
                f"{len(entry['notes'])} ticker notes · session {entry['session'] or 'unknown'}")
        if journal.has_run(data, entry["started_at"]):
            print(f"already in the journal: {line}")
            continue
        if args.dry_run:
            print(f"would add: {line}")
            continue
        path = journal.save_entry(data, entry, skip_existing=True)
        print(f"added {path.name}: {line}" if path else f"already in the journal: {line}")
        added += bool(path)
    for line in skipped:
        print(f"left out: {line}")
    if args.dry_run:
        print(f"dry run: nothing written, {len(skipped)} left out")
    else:
        print(f"{added} added, {len(entries) - added} already in the journal, {len(skipped)} left out")
    return 0


if __name__ == "__main__":
    sys.exit(main())
