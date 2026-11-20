# Stock tracker

A local dashboard for a watchlist of stocks and ETFs: trend and day-trade scores, trade plans, market mood and news, from free Yahoo data and two RSS feeds.
A small server on this PC refreshes the prices every 5 minutes from pre-market to after-hours and serves the page at http://127.0.0.1:8501, to this PC only.
Two simulated $100,000 accounts show whether the picks are any good: one trades the rules, the other trades on Claude's morning research.

Run the commands below in PowerShell, from the project folder.

## Running

Register the two scheduled tasks once:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_tasks.ps1 -Enable
```

- **StockTracker - App** starts the server with no window when you log on, and restarts it if it fails.
  At logon the page opens by itself in your default browser as soon as the server answers, and if no research run has finished since the most recent scheduled 6:10 AM run (say the PC was off at 6:10), it starts one, at most once a day.
- **StockTracker - Morning research** runs at 6:10 AM on weekdays (see [Morning research](#morning-research)).

Without `-Enable` the script registers both tasks switched off. Running it again replaces them, so it's safe to repeat.

Then open **http://127.0.0.1:8501** (http://localhost:8501 works too). The app task starts at your next logon; to start it now:

```powershell
Start-ScheduledTask -TaskName "StockTracker - App"
```

Other ways to run the server:

- `scripts\start_app.bat` starts it now, hidden, without the task, and opens the page too.
- `python server.py` runs it in a console, so you can watch it; Ctrl+C stops it. `python server.py --no-browser` starts it without opening the browser. `python server.py --no-loop` serves the page without the market loop, so nothing refreshes, trades or starts a research run on its own.

Only one server runs at a time: a second one exits with "Port 8501 is already in use".

### Logs

All in `logs\`:

| File | What's in it |
|---|---|
| `server.log` | the server and its market loop: refreshes, trades, errors |
| `server-console.log` | anything the hidden server prints, including a crash's traceback, with a `=== started` line per start |
| `fetch.log` | every price refresh |
| `research-task.log` | the morning task's output |
| `research-YYYYMMDD-HHMM.log` | each research run |

### Switching the tasks on and off

```powershell
Get-ScheduledTask -TaskName "StockTracker*" | Select-Object TaskName, State   # Ready or Running = on, Disabled = off
Get-ScheduledTask -TaskName "StockTracker*" | Enable-ScheduledTask           # both on
Get-ScheduledTask -TaskName "StockTracker*" | Disable-ScheduledTask          # both off
Disable-ScheduledTask -TaskName "StockTracker - App"                          # just one
```

Switching the app task off keeps it from starting at logon. To stop a server that's running, see below.

### Stopping the server

```powershell
Stop-ScheduledTask -TaskName "StockTracker - App"
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" | Where-Object CommandLine -like '*run_hidden.pyw*server.py*' | ForEach-Object { Stop-Process -Id $_.ProcessId }
```

The first line stops a server the app task started; the second stops one that `start_app.bat` started. In a console, press Ctrl+C. Once it has stopped, http://127.0.0.1:8501 no longer answers.

## The simulated accounts

- Two accounts, **Rules** and **Claude**, each start with $100,000 cash on the first trading day the server runs.
- Rules follows the trade plans mechanically. Claude trades only the orders its research runs write: the 6:10 AM run and any "Refresh analysis" presses.
- Both trade long only, with cash only, in whole shares, with no commissions and 0.05% slippage against them on every fill. Orders fill only in the regular session, 6:30 AM to 1:00 PM PT.
- **They only trade while this PC is on and awake and the server is running.** They never backfill: time the PC was off or asleep shows as a gap with no trades.
- Fills are approximated from 5-minute bars, so they're optimistic in fast moves. When one bar crosses both the stop and the target, the stop wins.

## Resetting the accounts

There's no reset button. To start both accounts over:

1. Stop the server (see [Stopping the server](#stopping-the-server)), and let any research run that's in progress finish.
2. Delete the accounts database and Claude's order files:

   ```powershell
   Remove-Item data\accounts.db, data\accounts.db-wal, data\accounts.db-shm, data\orders.* -ErrorAction SilentlyContinue
   ```

   The `-wal` and `-shm` files belong to the database: a leftover `-wal` next to a fresh database can corrupt it. The `orders.*` files hold Claude's orders waiting to be placed.
3. Start the server again. Both accounts start over with $100,000 on the next trading day it runs, which is today if today is one.

   To start them at a session's close instead (say, after the close, so the first trades are the next morning), run this with the server still stopped, after a price refresh (`python -m tracker.fetch --force`) so the snapshot holds that session; QQQ's close that day becomes the benchmark's baseline:

   ```powershell
   python -m tracker.simulate --start 2026-11-19
   ```

## Morning research

- Runs at **6:10 AM, Monday to Friday**, and skips market holidays. It never wakes the PC. If the PC was off or asleep at 6:10, the catch-up research runs at your next logon instead.
- The server catches up too: when it starts with the market loop and no run has finished (or failed) since the most recent scheduled 6:10 AM run (weekdays, market holidays skipped), it starts one, at most once a day. A run that's already going is never started twice. Each start logs a `catch-up research:` line in `logs\server.log` saying what it decided.
- Running `setup_tasks.ps1 -Enable` after 6:10 AM on a weekday can start a catch-up run right away, or at the next logon.
- It rewrites `analysis.md` and hands the Claude account its orders for the day.
- Each run is one deep research run on your Claude plan: one per weekday, plus any "Refresh analysis" presses.
- To switch it off: `Disable-ScheduledTask -TaskName "StockTracker - Morning research"`. `Enable-ScheduledTask` with the same name switches it back on.
- To run it by hand: `python -m tracker.research` (it runs even on a holiday).

## Removing

Stop the server (see [Stopping the server](#stopping-the-server)), then:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\remove_tasks.ps1
```

It removes both scheduled tasks, and the old "StockTracker - Morning fetch" task if it's still there. A task that isn't registered is skipped. The `data` and `logs` folders are left as they are.

## Tests

```powershell
python -m pytest
```
