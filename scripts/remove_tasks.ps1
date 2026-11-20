<#
.SYNOPSIS
Removes the stock tracker's scheduled tasks.

.DESCRIPTION
Unregisters "StockTracker - App" and "StockTracker - Morning research", and the old
"StockTracker - Morning fetch" task if it is still there. A task that is not registered is skipped.
The data and logs folders are left as they are. Stop the server first (README.md, "Stopping the server").

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\remove_tasks.ps1
#>

$ErrorActionPreference = 'Stop'

$TaskNames = 'StockTracker - App', 'StockTracker - Morning research', 'StockTracker - Morning fetch'

foreach ($name in $TaskNames) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Removed '$name'."
    }
    else {
        Write-Host "'$name' is not registered."
    }
}
