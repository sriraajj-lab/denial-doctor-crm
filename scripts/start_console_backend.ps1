<#
.SYNOPSIS
    Start WSL2 Postgres/Reacher and launch the DenialsDoctor Console Backend + APScheduler daemon.
#>
$ErrorActionPreference = "Stop"
$Phase0Root = Split-Path -Parent $PSScriptRoot
Push-Location $Phase0Root

$BindHost = "127.0.0.1"
$BindPort = 8000
if (Test-Path (Join-Path $Phase0Root ".env")) {
    foreach ($line in Get-Content (Join-Path $Phase0Root ".env")) {
        if ($line -match '^CONSOLE_HOST=(.+)$') { $BindHost = $matches[1].Trim() }
        if ($line -match '^CONSOLE_PORT=(\d+)$') { $BindPort = [int]$matches[1].Trim() }
    }
}

$alreadyUp = Get-NetTCPConnection -LocalAddress $BindHost -LocalPort $BindPort -State Listen -ErrorAction SilentlyContinue
if ($alreadyUp) {
    Write-Output "DenialsDoctor console backend already listening on http://${BindHost}:${BindPort}"
    Pop-Location
    exit 0
}

$createdNew = $false
$mutex = New-Object System.Threading.Mutex($false, "Local\DenialsDoctorConsoleBackend", [ref]$createdNew)
$hasHandle = $false
try {
    try {
        $hasHandle = $mutex.WaitOne(0, $false)
    }
    catch [System.Threading.AbandonedMutexException] {
        $hasHandle = $true
    }
    if (-not $hasHandle) {
        $PidFile = Join-Path $Phase0Root "data\console_backend.pid"
        $staleCleared = $false
        if (Test-Path $PidFile) {
            $oldPid = (Get-Content $PidFile -Raw -ErrorAction SilentlyContinue).Trim()
            if ($oldPid -match '^\d+$') {
                $stillListening = Get-NetTCPConnection -LocalAddress $BindHost -LocalPort $BindPort -State Listen -ErrorAction SilentlyContinue
                if (-not $stillListening) {
                    Stop-Process -Id ([int]$oldPid) -Force -ErrorAction SilentlyContinue
                    Start-Sleep -Seconds 1
                    try { $hasHandle = $mutex.WaitOne(2000, $false); $staleCleared = $hasHandle } catch {}
                }
            }
        }
        if (-not $staleCleared) {
            Write-Output "DenialsDoctor console backend already managed by another launcher instance."
            exit 0
        }
    }

    & (Join-Path $PSScriptRoot "ensure_infra.ps1")
    $Py = Join-Path $Phase0Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $Py)) {
        throw "Python venv not found at $Py"
    }

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Py -m src.db.migrate schema 2>&1 | Out-Null
    $ErrorActionPreference = $prevEap

    $PidFile = Join-Path $Phase0Root "data\console_backend.pid"
    $SupLogFile = Join-Path $Phase0Root "data\console_supervisor.log"
    $LogFile = Join-Path $Phase0Root "data\console_backend.log"
    $ErrFile = Join-Path $Phase0Root "data\console_backend.err.log"
    $PID | Set-Content -Path $PidFile -Encoding ascii

    while ($true) {
        Add-Content -Path $SupLogFile -Value ("[" + (Get-Date -Format "o") + "] Starting uvicorn on http://${BindHost}:${BindPort}")
        $uvProc = Start-Process -FilePath $Py `
            -ArgumentList @("-m", "uvicorn", "src.api.app:app", "--host", $BindHost, "--port", "$BindPort", "--log-level", "info") `
            -WorkingDirectory $Phase0Root `
            -NoNewWindow -Wait -PassThru `
            -RedirectStandardOutput $LogFile `
            -RedirectStandardError $ErrFile
        Add-Content -Path $SupLogFile -Value ("[" + (Get-Date -Format "o") + "] Backend exited (code $($uvProc.ExitCode)); restarting in 5s...")
        Start-Sleep -Seconds 5
        & (Join-Path $PSScriptRoot "ensure_infra.ps1") | Out-Null
    }
}
finally {
    if ($hasHandle) {
        try { $mutex.ReleaseMutex() } catch {}
    }
    $mutex.Dispose()
    Pop-Location
}
