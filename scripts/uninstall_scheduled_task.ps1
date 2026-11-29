<#
.SYNOPSIS
    Removes the Velov collector scheduled task. Collected data is NOT deleted.

.EXAMPLE
    .\scripts\uninstall_scheduled_task.ps1
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TaskName = "VelovCollector"
)

$ErrorActionPreference = "Stop"

if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
    Write-Host "No task named '$TaskName'. Nothing to do."
    return
}

if ($PSCmdlet.ShouldProcess($TaskName, "Unregister scheduled task")) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Task '$TaskName' removed. The database in data\ is untouched."
}
