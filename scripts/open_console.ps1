<#
.SYNOPSIS
    Launch the DenialsDoctor Console cleanly at http://localhost:3000 from one click.
    Starts DenialsDoctorConsoleAutostart / backend if not yet running, waits until port 3000 responds, and opens the browser.
#>
param(
    [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
$Phase0Root = Split-Path -Parent $PSScriptRoot
$FrontendPort = 3000
if (Test-Path (Join-Path $Phase0Root ".env")) {
    foreach ($line in Get-Content (Join-Path $Phase0Root ".env")) {
        if ($line -match '^FRONTEND_PORT=(\d+)$') { $FrontendPort = [int]$matches[1].Trim() }
    }
}
$ConsoleUrl = "http://localhost:$FrontendPort"
$HealthProbeUrl = "http://127.0.0.1:$FrontendPort/api/system/ping"

function Test-ConsoleUp {
    try {
        $resp = Invoke-WebRequest -Uri $HealthProbeUrl -UseBasicParsing -TimeoutSec 5
        return ($resp.StatusCode -eq 200)
    }
    catch {
        return $false
    }
}

if (-not (Test-ConsoleUp)) {
    $taskStarted = $false
    try {
        Start-ScheduledTask -TaskName "DenialsDoctorConsoleAutostart" -ErrorAction Stop
        $taskStarted = $true
    }
    catch {}

    if ($taskStarted) {
        for ($i = 0; $i -lt 90; $i++) {
            if (Test-ConsoleUp) { break }
            $taskState = (Get-ScheduledTask -TaskName "DenialsDoctorConsoleAutostart" -ErrorAction SilentlyContinue).State
            if ($taskState -ne "Running") { break }
            Start-Sleep -Seconds 1
        }
    }

    if (-not (Test-ConsoleUp)) {
        $StartScript = Join-Path $PSScriptRoot "start_console_backend.ps1"
        Start-Process -FilePath "powershell.exe" `
            -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", $StartScript) `
            -WorkingDirectory $Phase0Root `
            -WindowStyle Hidden | Out-Null

        for ($i = 0; $i -lt 60; $i++) {
            if (Test-ConsoleUp) { break }
            Start-Sleep -Seconds 1
        }
    }
}

if (-not (Test-ConsoleUp)) {
    throw "DenialsDoctor Console did not respond at $ConsoleUrl within startup timeout."
}

if (-not $NoBrowser) {
    Start-Process $ConsoleUrl
}
Write-Output "DenialsDoctor Console ready at $ConsoleUrl"
