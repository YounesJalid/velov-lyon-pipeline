<#
.SYNOPSIS
    Copies the production database from the Linux collector VM to this PC.

.DESCRIPTION
    When the collector runs on a remote Linux machine (deploy/linux/install.sh),
    the dashboard and the notebook need a local copy of its data. This script:
      1. runs "velov-snapshot" ON THE VM: a consistent copy of data/velov.duckdb,
         opened read-only for a fraction of a second (retries if the collector
         is writing), so collection is never blocked;
      2. downloads that copy with scp to data\vm\velov.duckdb (local mirror),
         replacing the previous mirror only once the download is complete;
      3. deletes the temporary copy on the VM;
      4. refreshes the analysis copy (data\analysis.duckdb) from the mirror,
         so the dashboard shows the new data right away.

    Nothing is ever written to the VM's production database.

    To make the dashboard button "Rafraîchir les données" and "velov-snapshot"
    use the mirror, set in your local .env (never committed):
        VELOV_ANALYSIS_SOURCE_DB=<project folder>\data\vm\velov.duckdb

.PARAMETER VmHost
    Address of the VM. Default: environment variable VELOV_VM_HOST.

.PARAMETER VmUser
    SSH user. Default: VELOV_VM_USER, or "velov".

.PARAMETER KeyPath
    Private SSH key. Default: VELOV_VM_KEY, or ssh's own default keys.

.PARAMETER RemoteDir
    Install folder on the VM, relative to the user's home. Default: velov-lyon-pipeline.

.EXAMPLE
    $env:VELOV_VM_HOST = "203.0.113.10"
    .\scripts\pull_vm_data.ps1 -KeyPath "$env:USERPROFILE\.ssh\my_vm_key"
#>
[CmdletBinding()]
param(
    [string]$VmHost = $env:VELOV_VM_HOST,
    [string]$VmUser = $(if ($env:VELOV_VM_USER) { $env:VELOV_VM_USER } else { "velov" }),
    [string]$KeyPath = $env:VELOV_VM_KEY,
    [string]$RemoteDir = "velov-lyon-pipeline"
)

$ErrorActionPreference = "Stop"

if (-not $VmHost) { throw "VM address missing: pass -VmHost or set VELOV_VM_HOST." }
if ($RemoteDir -notmatch '^[\w./-]+$') { throw "Invalid -RemoteDir: $RemoteDir" }

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$MirrorDir = Join-Path $ProjectRoot "data\vm"
$Mirror = Join-Path $MirrorDir "velov.duckdb"
$Partial = Join-Path $MirrorDir "velov.download.duckdb"
$RemoteExport = "data/export_for_pc.duckdb"
$Target = "$VmUser@$VmHost"

if (-not (Test-Path $Python)) {
    throw "python.exe not found: $Python. Create the venv and run: python -m pip install -e .[dev]"
}

$SshOptions = @("-o", "BatchMode=yes", "-o", "ConnectTimeout=15")
if ($KeyPath) {
    if (-not (Test-Path $KeyPath)) { throw "SSH key not found: $KeyPath" }
    $SshOptions += @("-i", $KeyPath)
}

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $Exe $($Arguments -join ' ')" }
}

New-Item -ItemType Directory -Force -Path $MirrorDir | Out-Null

Write-Host "1/4 Consistent copy on the VM ($Target)..."
Invoke-Checked ssh ($SshOptions + @($Target,
    "cd $RemoteDir && .venv/bin/velov-snapshot --source data/velov.duckdb --dest $RemoteExport"))

try {
    Write-Host "2/4 Download..."
    Remove-Item -LiteralPath $Partial -ErrorAction SilentlyContinue
    Invoke-Checked scp ($SshOptions + @("-q", "${Target}:$RemoteDir/$RemoteExport", $Partial))
    Move-Item -LiteralPath $Partial -Destination $Mirror -Force
}
finally {
    Write-Host "3/4 Cleanup on the VM..."
    & ssh @SshOptions $Target "rm -f $RemoteDir/$RemoteExport"
    Remove-Item -LiteralPath $Partial -ErrorAction SilentlyContinue
}

Write-Host "4/4 Refresh of the analysis copy..."
Invoke-Checked $Python @("-m", "velov_pipeline.snapshot", "--source", $Mirror)

Write-Host "Done. Local mirror: $Mirror"
