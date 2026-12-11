<#
.SYNOPSIS
    One-command runner for DenialsDoctor Phase 0 pipeline & tests.
.USAGE
    .\scripts\run_all.ps1                  # Run pipeline (fails fast if .env missing)
    .\scripts\run_all.ps1 -TestOnly        # Run pytest checkpoint suite (CP1, CP3, CP4, units)
    .\scripts\run_all.ps1 -SkipCollect     # Run stages 1-7 + Report A on existing signals_raw.csv
#>
param(
    [switch]$TestOnly,
    [switch]$SkipCollect,
    [switch]$SkipUrlCheck
)

$ErrorActionPreference = "Stop"
$Phase0Root = Split-Path -Parent $PSScriptRoot
Push-Location $Phase0Root

try {
    $Py = Join-Path $Phase0Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $Py)) {
        throw "Python 3.11 venv not found at $Py. Run: py -V:Astral/CPython3.11.15 -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt"
    }

    Write-Output "=== Port 25 Reachability Check ==="
    $port25 = Test-NetConnection gmail-smtp-in.l.google.com -Port 25 -InformationLevel Quiet
    Write-Output "Port 25 open: $port25"

    if (-not (Test-NetConnection 127.0.0.1 -Port 5432 -InformationLevel Quiet -WarningAction SilentlyContinue)) {
        Write-Output "=== Ensuring Postgres Infra ==="
        & (Join-Path $PSScriptRoot "ensure_infra.ps1")
    }

    Write-Output "=== Running Pytest Suite ==="
    & $Py -m pytest -v
    if ($LASTEXITCODE -ne 0) {
        throw "Pytest failed with exit code $LASTEXITCODE"
    }

    if ($TestOnly) {
        Write-Output "TestOnly completed cleanly."
        exit 0
    }

    if (-not (Test-Path (Join-Path $Phase0Root ".env"))) {
        throw ".env file missing in $Phase0Root. Copy .env.example to .env and populate keys before running live collection."
    }

    $cliArgs = @("-m", "src.cli", "pipeline")
    if ($SkipCollect) { $cliArgs += "--skip-collect" }
    if ($SkipUrlCheck) { $cliArgs += "--skip-url-check" }

    Write-Output "=== Running Phase 0 Pipeline ==="
    & $Py @cliArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Pipeline failed with exit code $LASTEXITCODE"
    }

    Write-Output "=== Generating Reports ==="
    & $Py scripts\report.py --report A
    if ($LASTEXITCODE -ne 0) {
        throw "Report generation failed with exit code $LASTEXITCODE"
    }

    Write-Output "Phase 0 run_all.ps1 finished cleanly."
}
finally {
    Pop-Location
}
