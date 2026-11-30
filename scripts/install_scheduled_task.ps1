<#
.SYNOPSIS
    Registers the Velov collector in the Windows Task Scheduler (every N minutes).

.DESCRIPTION
    Creates (or replaces) the task "VelovCollector" for the current user.
    The task runs "pythonw.exe -m velov_pipeline.cli" from the project virtual
    environment: no console window, logs go to logs\collector.log.

    By default the task may wake the PC from sleep to run ("wake to run").
    Windows only honours this when wake timers are allowed by the power plan
    (usually on AC power, not on battery). Use -NoWake to disable it.

    Limits (by design, no password stored):
    - runs only while you are logged in to Windows;
    - does not run while the PC is off, or asleep when wake timers are not
      allowed (missed runs are skipped, the next one starts at the next interval).

.EXAMPLE
    .\scripts\install_scheduled_task.ps1
    .\scripts\install_scheduled_task.ps1 -IntervalMinutes 10 -NoWake
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [ValidateRange(1, 60)]
    [int]$IntervalMinutes = 5,
    [string]$TaskName = "VelovCollector",
    [switch]$NoWake
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PythonW = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"

if (-not (Test-Path $PythonW)) {
    throw "pythonw.exe not found: $PythonW. Create the venv and run: python -m pip install -e .[dev]"
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonW `
    -Argument "-m velov_pipeline.cli" `
    -WorkingDirectory $ProjectRoot

# Start one minute from now, then repeat forever.
$Trigger = New-ScheduledTaskTrigger `
    -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 4)
$Settings.WakeToRun = -not $NoWake

$Principal = New-ScheduledTaskPrincipal `
    -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive `
    -RunLevel Limited

$Description = "Velov Lyon: collects GBFS station status every $IntervalMinutes min " +
    "(project $ProjectRoot)."

if ($PSCmdlet.ShouldProcess($TaskName, "Register scheduled task")) {
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Description $Description `
        -Action $Action `
        -Trigger $Trigger `
        -Settings $Settings `
        -Principal $Principal `
        -Force | Out-Null

    $task = Get-ScheduledTask -TaskName $TaskName
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host ("Task '$TaskName' registered: state=$($task.State), " +
        "next run=$($info.NextRunTime), wake to run=$($task.Settings.WakeToRun)")
    Write-Host "Check with: .venv\Scripts\velov-check.exe"
}
