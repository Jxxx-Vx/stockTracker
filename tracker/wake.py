"""Waking the PC for the market (Settings → "Wake the PC for the market", off by default).

When it is on:
- a scheduled task, "StockTracker - Wake", wakes the PC from sleep at WAKE_AT_PT on weekdays and starts the
  tracker if it isn't running (a second copy exits at once: the port is taken), and the 6:10 research task gets
  "wake the computer to run" too;
- while the PC is awake, the market loop keeps it from going back to sleep from WAKE_AT_PT until
  AWAKE_AFTER_CLOSE after the close on trading days, and for as long as a research run is going.
When it is off, the wake task is removed, the research task no longer wakes the PC, and nothing holds it awake.

Only Windows, and only sleep or hibernate: a PC that is shut down can't be woken by a scheduled task. Wake timers
must be allowed in the power plan (`wake_timers()` reads it); laptops often block them on battery.
"""

import ctypes
import logging
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

from tracker.market import ET, PT, is_trading_day, regular_close

log = logging.getLogger(__name__)

WAKE_TASK = "StockTracker - Wake"
RESEARCH_TASK = "StockTracker - Morning research"
WAKE_AT_PT = time(6, 0)                     # before the 6:10 research and the 6:30 open
AWAKE_AFTER_CLOSE = timedelta(minutes=15)   # room for the last cycle's fills and the end-of-day exits
POWERSHELL_TIMEOUT_SECONDS = 30
PROJECT = Path(__file__).resolve().parent.parent

# SetThreadExecutionState flags: keep the system (not the display) awake while the calling thread asks.
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001

SUPPORTED = sys.platform == "win32"


def should_stay_awake(now: datetime, research_running: bool = False) -> bool:
    """True from WAKE_AT_PT until AWAKE_AFTER_CLOSE after the close on a trading day, or while research runs."""
    if research_running:
        return True
    local = now.astimezone(PT)
    day = local.date()
    if not is_trading_day(day):
        return False
    start = datetime.combine(day, WAKE_AT_PT, PT)
    end = datetime.combine(day, regular_close(day), ET) + AWAKE_AFTER_CLOSE  # the close is an ET time
    return start <= local < end


_holding = False


def keep_awake(on: bool) -> None:
    """Ask Windows to keep the system awake (on) or let it sleep again (off). Must be called from a thread that
    lives as long as the hold should: the market loop's. A no-op off Windows and when nothing changes."""
    global _holding
    if not SUPPORTED or on == _holding:
        return
    flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if on else 0)
    if ctypes.windll.kernel32.SetThreadExecutionState(flags):  # type: ignore[attr-defined]
        _holding = on
        log.info("wake: %s", "keeping the PC awake for the market" if on else "letting the PC sleep again")


def wake_time_local(day: date | None = None) -> str:
    """WAKE_AT_PT in this PC's local time, "HH:MM", for the task's trigger (re-registered at each server start,
    so a different local time zone follows daylight saving)."""
    day = day or datetime.now(PT).date()
    return datetime.combine(day, WAKE_AT_PT, PT).astimezone().strftime("%H:%M")


def _ps(script: str) -> tuple[bool, str]:
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=POWERSHELL_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return done.returncode == 0, (done.stderr or done.stdout).strip()


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def sync_task(enabled: bool) -> tuple[bool, str]:
    """Register (enabled) or remove (not) the wake task, and set the research task's wake flag to match.
    (ok, a short message for the page and the log)."""
    if not SUPPORTED:
        return False, "Waking the PC is only available on Windows."
    if not enabled:
        ok, out = _ps(
            f"Unregister-ScheduledTask -TaskName {_quote(WAKE_TASK)} -Confirm:$false -ErrorAction SilentlyContinue;"
            f"$t = Get-ScheduledTask -TaskName {_quote(RESEARCH_TASK)} -ErrorAction SilentlyContinue;"
            "if ($t) { $t.Settings.WakeToRun = $false; Set-ScheduledTask -InputObject $t | Out-Null }"
        )
        return ok, "Off: the PC is no longer woken for the market." if ok else f"Couldn't remove the wake task: {out}"
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pythonw = Path(sys.executable)
    launcher = PROJECT / "scripts" / "run_hidden.pyw"
    arguments = f'"{launcher}" server-console server.py --no-browser'
    script = (
        "$ErrorActionPreference = 'Stop';"
        f"$user = \"$env:USERDOMAIN\\$env:USERNAME\";"
        f"$action = New-ScheduledTaskAction -Execute {_quote(str(pythonw))} -Argument {_quote(arguments)}"
        f" -WorkingDirectory {_quote(str(PROJECT))};"
        f"$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday"
        f" -At {_quote(wake_time_local())};"
        "$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited;"
        "$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries"
        " -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew;"
        f"Register-ScheduledTask -TaskName {_quote(WAKE_TASK)} -Description"
        f" {_quote('Wakes the PC before the market opens and starts the stock tracker (Settings: Wake the PC for the market).')}"
        " -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null;"
        f"$t = Get-ScheduledTask -TaskName {_quote(RESEARCH_TASK)} -ErrorAction SilentlyContinue;"
        "if ($t) { $t.Settings.WakeToRun = $true; Set-ScheduledTask -InputObject $t | Out-Null }"
    )
    ok, out = _ps(script)
    if not ok:
        return False, f"Couldn't set up the wake task: {out}"
    return True, f"On: the PC wakes at {wake_time_local()} on weekdays and stays awake through the close."


_timers_cache: tuple[float, str] | None = None
TIMERS_CACHE_SECONDS = 600


def wake_timers() -> str:
    """Whether the power plan allows wake timers on mains power: "on", "off" or "unknown" (read at most every
    TIMERS_CACHE_SECONDS)."""
    global _timers_cache
    if not SUPPORTED:
        return "unknown"
    import time as _time
    if _timers_cache and _time.monotonic() - _timers_cache[0] < TIMERS_CACHE_SECONDS:
        return _timers_cache[1]
    value = _read_wake_timers()
    _timers_cache = (_time.monotonic(), value)
    return value


def _read_wake_timers() -> str:
    try:
        out = subprocess.run(
            ["powercfg", "/q", "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE"], capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    for line in out.splitlines():
        if "Current AC Power Setting Index" in line:
            return "off" if line.strip().endswith("0x00000000") else "on"
    return "unknown"


def status(enabled: bool) -> dict:
    """What the Settings panel says under the switch."""
    if not SUPPORTED:
        return {"supported": False, "note": "Only available on Windows."}
    timers = wake_timers()
    note = (f"Wakes the PC at {wake_time_local()} on weekdays and keeps it awake until after the close and during "
            "research. Only from sleep, not shut down.") if enabled else "Off: the PC sleeps as usual."
    if enabled and timers == "off":
        note += " Wake timers are switched off in your power plan, so Windows will ignore it: turn on Power Options"
        note += " → Sleep → Allow wake timers."
    return {"supported": True, "timers": timers, "note": note}
