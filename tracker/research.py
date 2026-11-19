"""The research run: Claude Code headless rewrites the analysis, and a bad run changes nothing."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from tracker.config import (
    MIN_ANALYSIS_CHARS,
    RESEARCH_LOCK_STALE_MINUTES,
    ROOT,
    Paths,
    Settings,
    load_settings,
    paths,
)
from tracker.events import Event, earnings_events, load_events, merge_events, parse_events_toml, upcoming
from tracker.market import PT
from tracker.snapshot import atomic_write_text, load_snapshot

REQUIRED_HEADINGS = (
    "## Big picture",
    "## Stories behind the news",
    "## My view on the trend picks",
    "## Day-trade notes for today",
    "## Risks and what I'm watching",
)

LOCK_FILE = "research.lock"
STATUS_FILE = "research_status.json"
ANALYSIS_NEXT_FILE = "analysis.next.md"
EVENTS_NEXT_FILE = "events_research.next.toml"
EVENTS_FILE = "events_research.toml"

# The only files the headless run may write, relative to the home folder it runs in.
WRITABLE_FILES = (f"data/{ANALYSIS_NEXT_FILE}", f"data/{EVENTS_NEXT_FILE}")
# The built-in tools the run gets at all; everything else, MCP servers included, is switched off.
BUILTIN_TOOLS = "WebSearch,WebFetch,Read,Write,Edit"
# Reads stay inside the folder the run starts in, so it cannot open credentials or other projects.
READABLE_FILES = "Read(./**)"
# Loaded with --settings: switches hooks off, so nothing outside this command can approve a tool call.
SETTINGS_FILE = ROOT / "prompts" / "research_settings.json"
# With --restricted the CLI ignores user, project and local settings; this also keeps the user's out by name.
SETTING_SOURCES = "project,local"
DENIED_TOOLS = ("Bash", "PowerShell", "NotebookEdit", "Agent", "Task", "Skill")

CLI_DEFAULT_MODEL = "cli-default"
# A model the CLI rejects fails at once; a failure later than this is something else.
MODEL_REJECTED_WITHIN_SECONDS = 60
# How the CLI words a rejected model (seen on 2.1.257 and 2.1.328), lower case.
MODEL_REJECTION_MARKERS = (
    "does not support this model",
    "unrecognized_model",
    "issue with the selected model",
    "invalid model",
)
HEADLINES_PER_TICKER = 8
MESSAGE_MAX_CHARS = 300

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)

Runner = Callable[[list[str], str, Path, float], tuple[int, str, str]]


# --- Checking what the run wrote ---------------------------------------------


def validate_analysis(text: str) -> list[str]:
    """What is wrong with an analysis: each required heading must be a line of its own."""
    lines = {line.strip() for line in text.splitlines()}
    problems = [f"missing heading: {h}" for h in REQUIRED_HEADINGS if h not in lines]
    if len(text) < MIN_ANALYSIS_CHARS:
        problems.append("too short")
    return problems


def validate_events_text(text: str) -> list[str]:
    """What is wrong with a research events file: bad TOML, or any entry the app would skip."""
    return parse_events_toml(text, EVENTS_NEXT_FILE)[1]


# --- One run at a time -------------------------------------------------------


def _lock_is_fresh(lock: Path, now: datetime, stale_minutes: float) -> bool:
    try:
        held_since = lock.stat().st_mtime
    except FileNotFoundError:
        return False
    return now.timestamp() - held_since <= stale_minutes * 60


def acquire_lock(lock: Path, now: datetime, stale_minutes: float = RESEARCH_LOCK_STALE_MINUTES) -> bool:
    """Take the lock as of `now`; False if another run holds it. A stale lock is reclaimed."""
    if _lock_is_fresh(lock, now, stale_minutes):
        return False
    lock.unlink(missing_ok=True)
    try:
        handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(handle, "w", encoding="utf-8") as f:
        f.write(now.isoformat())
    os.utime(lock, (now.timestamp(), now.timestamp()))
    return True


def release_lock(lock: Path) -> None:
    lock.unlink(missing_ok=True)


def is_running(data_dir: Path, now: datetime) -> bool:
    """Whether a research run holds the lock and the lock isn't stale."""
    return _lock_is_fresh(Path(data_dir) / LOCK_FILE, now, RESEARCH_LOCK_STALE_MINUTES)


# --- Status ------------------------------------------------------------------


def _blank_status() -> dict:
    return {
        "state": None,
        "started_at": None,
        "finished_at": None,
        "duration_seconds": None,
        "model": None,
        "cost_usd": None,
        "message": None,
        "log": None,
    }


def read_status(data_dir: Path) -> dict:
    """The latest run's status; every value is None before the first run."""
    status = _blank_status()
    path = Path(data_dir) / STATUS_FILE
    if path.exists():
        status |= json.loads(path.read_text(encoding="utf-8"))
    return status


def _write_status(data_dir: Path, status: dict) -> None:
    atomic_write_text(data_dir / STATUS_FILE, json.dumps(status, indent=1))


# --- Prompt ------------------------------------------------------------------


def _score_line(result: dict, score_field: str) -> str:
    score = result.get(score_field)
    scored = f"{score:.0f}" if score is not None else "not scored"
    line = f"- {result['symbol']}: {scored} ({result.get('status')}) - {result.get('reason', '')}"
    flags = result.get("flags")
    return f"{line} | flags: {', '.join(flags)}" if flags else line


def _headline_lines(headlines: dict) -> list[str]:
    lines = []
    for symbol, items in headlines.items():
        newest = sorted(items, key=lambda h: h.get("published") or "", reverse=True)[:HEADLINES_PER_TICKER]
        lines.append(f"{symbol} ({len(items)} headlines, newest {len(newest)} shown):")
        lines += [
            f"- {h.get('published')} | {h.get('title')} | {h.get('source')} | "
            f"sentiment {h.get('compound', 0):+.2f} | {h.get('url')}"
            for h in newest
        ]
    return lines


def summarize_snapshot(meta: dict | None) -> str:
    """The snapshot as text for the prompt: picks, every score with its reason and flags, top headlines."""
    if not meta:
        return "No price snapshot is available yet, so there are no scores or picks to react to."
    lines = [
        f"Market session: {meta.get('session')} (session date {meta.get('session_date')}); "
        f"prices fetched {meta.get('fetched_at')} UTC.",
        f"Trend picks: {', '.join(meta.get('trend_picks', [])) or 'none'}",
        f"Day-trade picks: {', '.join(meta.get('day_picks', [])) or 'none'}",
        "",
        "Trend scores (0-100, for holding weeks to months):",
        *(_score_line(r, "total") for r in meta.get("trend", [])),
        "",
        "Day-trade scores (0-100, today only):",
        *(_score_line(r, "score") for r in meta.get("day", [])),
        "",
        "Headlines (time in UTC | title | source | automatic sentiment from -1 to +1 | link):",
        *_headline_lines(meta.get("headlines", {})),
    ]
    if meta.get("errors"):
        lines += ["", "Data problems in this snapshot:", *(f"- {e}" for e in meta["errors"])]
    return "\n".join(lines)


def _event_line(event: Event) -> str:
    when = f"{event.day:%a %Y-%m-%d}" + (f" {event.time_label}" if event.time_label else "")
    certainty = "estimated date" if event.estimated else "confirmed" if event.confirmed else "not confirmed"
    parts = [f"- {when}: {event.title}", f"{event.kind}, {event.impact} impact", certainty]
    if event.tickers:
        parts.append(", ".join(event.tickers))
    if event.source:
        parts.append(event.source)
    return " | ".join(parts)


def build_prompt(
    template: str,
    meta: dict | None,
    events: list[Event],
    analysis_text: str,
    research_events_text: str,
    now: datetime,
) -> str:
    """The research prompt: the template with the time, snapshot, events and previous outputs filled in."""
    moment = now.astimezone(PT)
    clock = moment.strftime("%I:%M %p").lstrip("0")
    values = {
        "NOW": f"{moment:%A, %B} {moment.day}, {moment.year}, {clock}",
        "SNAPSHOT": summarize_snapshot(meta),
        "EVENTS": "\n".join(_event_line(e) for e in events) or "(no events in the window)",
        "ANALYSIS": analysis_text.strip() or "(none yet: this is the first analysis)",
        "RESEARCH_EVENTS": research_events_text.strip() or "(none yet)",
    }
    # One pass, so a placeholder that appears inside an input is left as it is.
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values.get(m.group(1), m.group(0)), template)


def _read_text_or_empty(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _upcoming_events(p: Paths, settings: Settings, meta: dict | None, today: date) -> list[Event]:
    """The app's "Coming up" list: hand-kept, research and Yahoo earnings dates for the window."""
    manual, _ = load_events(p.events, "events.toml")
    research, _ = load_events(p.data / EVENTS_FILE, EVENTS_FILE)
    earnings_dates = {
        symbol: [date.fromisoformat(day) for day in days] for symbol, days in (meta or {}).get("earnings", {}).items()
    }
    names = {t.symbol: t.name for t in settings.tickers}
    return upcoming(merge_events(manual, research, earnings_events(earnings_dates, names)), today)


# --- Running Claude ----------------------------------------------------------


def claude_command(model: str | None, claude_path: str) -> list[str]:
    """The headless command: web search and fetch, reads inside the run's folder, writes to the two next files.

    The user's own Claude Code settings, hooks, plugins and MCP servers are all kept out of the run.
    """
    write_rules = [f"{tool}({path})" for path in WRITABLE_FILES for tool in ("Write", "Edit")]
    return [
        claude_path,
        "-p",
        *(["--model", model] if model else []),
        "--output-format",
        "json",
        "--restricted",
        "--setting-sources",
        SETTING_SOURCES,
        "--settings",
        str(SETTINGS_FILE),
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--tools",
        BUILTIN_TOOLS,
        "--allowedTools",
        "WebSearch",
        "WebFetch",
        READABLE_FILES,
        *write_rules,
        "--disallowedTools",
        *DENIED_TOOLS,
    ]


def _kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW, check=False
    )


def run_claude(cmd: list[str], prompt: str, cwd: Path, timeout_s: float) -> tuple[int, str, str]:
    """Run the CLI with the prompt on stdin; returns (exit code, stdout, stderr). Raises TimeoutError."""
    process = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    try:
        stdout, stderr = process.communicate(prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        # claude.cmd starts node underneath; killing only the shell would leave the run going.
        _kill_tree(process.pid)
        process.communicate()
        raise TimeoutError(f"claude ran longer than {timeout_s:.0f} s") from None
    return process.returncode, stdout, stderr


def _cli_result(stdout: str) -> dict:
    """The CLI's JSON result object, or {} when stdout isn't one."""
    try:
        parsed = json.loads(stdout)
    except ValueError:
        return {}
    if isinstance(parsed, list):  # with verbose output the CLI prints every message; the result is last
        parsed = next((m for m in reversed(parsed) if isinstance(m, dict) and m.get("type") == "result"), {})
    return parsed if isinstance(parsed, dict) else {}


def _last_line(*texts: str) -> str:
    """The last non-empty line of the first text that has one, kept short enough for the status."""
    for text in texts:
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if lines:
            return lines[-1][:MESSAGE_MAX_CHARS]
    return "no output"


def _append_log(log: Path, title: str, body: str) -> None:
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"===== {title} =====\n{body.rstrip()}\n\n")


def _model_was_rejected(stdout: str, stderr: str) -> bool:
    """Whether the CLI's own error text, not the rest of its JSON, says it refused the model."""
    result = _cli_result(stdout)
    said = str(result.get("result") or "") if result else stdout
    return any(marker in f"{said} {stderr}".lower() for marker in MODEL_REJECTION_MARKERS)


def _events_problems(events_next: Path) -> list[str]:
    """What is wrong with the events file the run wrote; nothing if it wrote none."""
    if not events_next.exists():
        return []
    try:
        text = events_next.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        return [f"{EVENTS_NEXT_FILE}: {err}"]
    return validate_events_text(text)


def _check_and_swap(p: Paths) -> tuple[list[str], list[str]]:
    """Swap in what is sound; returns (analysis problems, events problems).

    A bad analysis changes nothing. A good one goes in even when the events file has to be left behind.
    """
    analysis_next = p.data / ANALYSIS_NEXT_FILE
    events_next = p.data / EVENTS_NEXT_FILE
    if not analysis_next.exists():
        return [f"{ANALYSIS_NEXT_FILE} was not written"], []
    problems = validate_analysis(analysis_next.read_text(encoding="utf-8"))
    if problems:
        return problems, []
    events_problems = _events_problems(events_next)
    os.replace(analysis_next, p.analysis)
    if events_next.exists() and not events_problems:
        os.replace(events_next, p.data / EVENTS_FILE)
    return [], events_problems


def _research(
    p: Paths, settings: Settings, model: str, started: datetime, now, runner: Runner, claude_path, log: Path
) -> dict:
    """Steps 3 to 9 of a run; returns the status fields it settles."""
    snapshot = load_snapshot(p.data)
    meta = snapshot.meta if snapshot else None
    prompt = build_prompt(
        p.prompt.read_text(encoding="utf-8"),
        meta,
        _upcoming_events(p, settings, meta, started.astimezone(PT).date()),
        _read_text_or_empty(p.analysis),
        _read_text_or_empty(p.data / EVENTS_FILE),
        started,
    )
    _append_log(log, "prompt", prompt)

    claude_path = claude_path or shutil.which("claude")
    if not claude_path:
        return {"state": "failed", "message": "the claude command was not found on PATH"}
    if not SETTINGS_FILE.exists():
        return {"state": "failed", "message": f"{SETTINGS_FILE} is missing, so the run would not be isolated"}
    for name in (ANALYSIS_NEXT_FILE, EVENTS_NEXT_FILE):
        (p.data / name).unlink(missing_ok=True)

    timeout_s = settings.research_timeout_minutes * 60
    outcome = {}
    fallback_note = ""
    try:
        attempt_started = now()
        code, stdout, stderr = runner(claude_command(model, claude_path), prompt, p.home, timeout_s)
        _append_log(log, f"claude --model {model}: exit code {code}", f"stdout:\n{stdout}\n\nstderr:\n{stderr}")
        rejected_fast = now() - attempt_started <= timedelta(seconds=MODEL_REJECTED_WITHIN_SECONDS)
        if code != 0 and rejected_fast and _model_was_rejected(stdout, stderr):
            fallback_note = f"; {model} was rejected, so the CLI's default model was used"
            outcome["model"] = CLI_DEFAULT_MODEL
            _append_log(log, "fallback", f"{model} was rejected; running again on the CLI's default model")
            code, stdout, stderr = runner(claude_command(None, claude_path), prompt, p.home, timeout_s)
            _append_log(log, f"claude (default model): exit code {code}", f"stdout:\n{stdout}\n\nstderr:\n{stderr}")
    except TimeoutError:
        return outcome | {"state": "failed", "message": f"timed out after {settings.research_timeout_minutes} min"}

    result = _cli_result(stdout)
    if isinstance(result.get("total_cost_usd"), (int, float)):
        outcome["cost_usd"] = result["total_cost_usd"]
    if code != 0 or result.get("is_error"):
        detail = _last_line(str(result.get("result") or ""), stderr, stdout)
        return outcome | {"state": "failed", "message": f"claude failed (exit code {code}): {detail}"}

    problems, events_problems = _check_and_swap(p)
    if problems:
        return outcome | {"state": "failed", "message": "; ".join(problems)}
    events_note = f"; events file kept: {'; '.join(events_problems)}"[:MESSAGE_MAX_CHARS] if events_problems else ""
    return outcome | {"state": "done", "message": f"analysis updated{fallback_note}{events_note}"}


def run_research(
    settings: Settings | None = None,
    *,
    model: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(PT),
    runner: Runner = run_claude,
    claude_path: str | None = None,
) -> dict:
    """Run one research pass and return its status. Never raises; a failed run leaves the old files alone."""
    p = paths()
    lock = p.data / LOCK_FILE
    started = now()
    if not acquire_lock(lock, started):
        return read_status(p.data) | {"state": "running", "message": "already running"}

    log = p.logs / f"research-{started.astimezone(PT):%Y%m%d-%H%M}.log"
    status = _blank_status() | {"state": "running", "started_at": started.isoformat(), "log": str(log)}
    try:
        try:
            settings = settings or load_settings()
            status["model"] = model or settings.research_model
            _write_status(p.data, status)
            status |= _research(p, settings, status["model"], started, now, runner, claude_path, log)
        except Exception as exc:
            _append_log(log, "error", traceback.format_exc())
            status |= {"state": "failed", "message": f"{type(exc).__name__}: {exc}"[:MESSAGE_MAX_CHARS]}
        finished = now()
        status |= {
            "finished_at": finished.isoformat(),
            "duration_seconds": round((finished - started).total_seconds()),
        }
        _append_log(log, "result", json.dumps(status, indent=1))
        _write_status(p.data, status)
    finally:
        release_lock(lock)
    return status


def launch_background(model: str | None = None) -> None:
    """Start a research run in its own windowless process and return at once."""
    subprocess.Popen(
        [sys.executable, "-m", "tracker.research", *(["--model", model] if model else [])],
        cwd=paths().home,
        creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Research the news and rewrite analysis.md.")
    parser.add_argument("--model", help="run this once on another model, without changing watchlist.toml")
    args = parser.parse_args(argv)
    status = run_research(model=args.model)
    print(f"{status['state']}: {status['message']}")
    return 0 if status["state"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
