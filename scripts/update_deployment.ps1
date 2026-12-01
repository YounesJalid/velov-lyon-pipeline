<#
.SYNOPSIS
    Updates the deployment folder to the latest "main" and reinstalls the package.

.DESCRIPTION
    Run this script FROM THE DEPLOYMENT FOLDER (the clone that the scheduled
    task uses), never from the development folder. It:
      1. checks that the folder is on branch "main" with no local changes;
      2. pauses the scheduled task so no collection runs during the update;
      3. pulls "main" (fast-forward only, never rewrites history);
      4. reinstalls the package in the deployment virtual environment;
      5. resumes the scheduled task, even if a step failed.
    A task that was already disabled (for example after moving collection to
    a Linux VM) is left disabled: the script only resumes what it paused.

.EXAMPLE
    C:\MyWorkSpaceProject\velov-lyon-pipeline-deploy\scripts\update_deployment.ps1
#>
[CmdletBinding()]
param(
    [string]$TaskName = "VelovCollector"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $Exe $($Arguments -join ' ')" }
}

Push-Location $ProjectRoot
try {
    $branch = (git rev-parse --abbrev-ref HEAD).Trim()
    if ($branch -ne "main") { throw "Deployment folder must be on 'main' (current: $branch)." }
    if (git status --porcelain) { throw "Deployment folder has local changes. Aborting." }

    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    # Pause only a task that is enabled, and remember it: a disabled task stays disabled.
    $paused = $false
    if (-not $task) {
        Write-Host "Task '$TaskName' not found: nothing to pause."
    }
    elseif ($task.State -eq "Disabled") {
        Write-Host "Task '$TaskName' is disabled: left as is."
    }
    else {
        Disable-ScheduledTask -TaskName $TaskName | Out-Null
        $paused = $true
        Write-Host "Task '$TaskName' paused."
    }
    try {
        $before = (git rev-parse --short HEAD).Trim()
        Invoke-Checked git @("pull", "--ff-only", "origin", "main")
        Invoke-Checked $Python @("-m", "pip", "install", "--quiet", "-e", ".")
        $after = (git rev-parse --short HEAD).Trim()
        Write-Host "Deployment updated: $before -> $after"
    }
    finally {
        if ($paused) {
            Enable-ScheduledTask -TaskName $TaskName | Out-Null
            Write-Host "Task '$TaskName' resumed."
        }
    }
}
finally {
    Pop-Location
}
