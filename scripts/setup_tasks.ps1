<#
.SYNOPSIS
Registers the stock tracker's two scheduled tasks for the current user.

.DESCRIPTION
"StockTracker - App" runs the stock tracker server (http://127.0.0.1:8501) with no window when you
log on, opens the page once it answers, and catches up the morning research if it was missed; restarts it
if it fails.
"StockTracker - Morning research" runs the research at 6:10 AM on weekdays; it skips market holidays.

Both run as you, only while you are logged on (so no password is stored), from the project folder,
through pythonw.exe and scripts\run_hidden.pyw. Their output goes to logs\server-console.log and
logs\research-task.log.

Without -Enable the tasks are registered switched off. Running the script again replaces both tasks,
and removes the old "StockTracker - Morning fetch" task if it is still there: the server fetches now.

.PARAMETER Enable
Register both tasks switched on.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\setup_tasks.ps1 -Enable
#>
param(
    [switch]$Enable
)

$ErrorActionPreference = 'Stop'

$AppTask = 'StockTracker - App'
$ResearchTask = 'StockTracker - Morning research'
$OldFetchTask = 'StockTracker - Morning fetch'
$Weekdays = 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'

$Project = Split-Path -Parent $PSScriptRoot
$Launcher = Join-Path $PSScriptRoot 'run_hidden.pyw'
$User = "$env:USERDOMAIN\$env:USERNAME"

$Python = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($null -eq $Python) {
    Write-Host 'python was not found on PATH.' -ForegroundColor Red
    Write-Host 'Install Python 3.13 from python.org, then run this again.' -ForegroundColor Red
    exit 1
}
$Pythonw = Join-Path (Split-Path -Parent $Python.Source) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $Pythonw -PathType Leaf)) {
    Write-Host "pythonw.exe was not found beside $($Python.Source), the python on PATH." -ForegroundColor Red
    Write-Host 'Put a python.org install of Python 3.13 first on PATH, then run this again.' -ForegroundColor Red
    exit 1
}

function Register-TrackerTask {
    param(
        [string]$Name,
        [string]$Description,
        [string]$Arguments,
        $Trigger,
        [hashtable]$Settings
    )
    $action = New-ScheduledTaskAction -Execute $Pythonw -Argument $Arguments -WorkingDirectory $Project
    $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
    $settingsSet = New-ScheduledTaskSettingsSet @Settings -Disable:(-not $Enable)
    Register-ScheduledTask -TaskName $Name -Description $Description -Action $action -Trigger $Trigger `
        -Principal $principal -Settings $settingsSet -Force | Out-Null
}

try {
    if (Get-ScheduledTask -TaskName $OldFetchTask -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $OldFetchTask -Confirm:$false
        Write-Host "Removed the old task '$OldFetchTask': the server's market loop fetches the prices now."
    }

    Register-TrackerTask -Name $AppTask `
        -Description 'Runs the stock tracker server (http://127.0.0.1:8501) with no window, opens the page once it answers, and catches up the morning research if it was missed; restarts it if it fails.' `
        -Arguments ('"{0}" server-console server.py' -f $Launcher) `
        -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $User) `
        -Settings @{
            RestartCount               = 3
            RestartInterval            = New-TimeSpan -Minutes 1
            ExecutionTimeLimit         = [TimeSpan]::Zero
            AllowStartIfOnBatteries    = $true
            DontStopIfGoingOnBatteries = $true
            MultipleInstances          = 'IgnoreNew'
        }

    Register-TrackerTask -Name $ResearchTask `
        -Description "The stock tracker's morning research on weekdays; skips market holidays." `
        -Arguments ('"{0}" research-task -m tracker.research --scheduled' -f $Launcher) `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Weekdays -At '6:10 AM') `
        -Settings @{
            WakeToRun                  = $true
            StartWhenAvailable         = $true
            ExecutionTimeLimit         = New-TimeSpan -Hours 1
            AllowStartIfOnBatteries    = $true
            DontStopIfGoingOnBatteries = $true
        }
}
catch {
    Write-Host "Could not register the scheduled tasks: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'If that says "Access is denied", run this again from a PowerShell window opened'
    Write-Host 'with "Run as administrator".'
    exit 1
}

Get-ScheduledTask -TaskName 'StockTracker*' | Format-Table TaskName, State -AutoSize
if ($Enable) {
    Write-Host 'Both tasks are on. The app starts at your next logon; to start it now:'
    Write-Host "    Start-ScheduledTask -TaskName '$AppTask'"
}
else {
    Write-Host 'Both tasks are registered but switched off. To switch them on, run this again with -Enable.'
}
