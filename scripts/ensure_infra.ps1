<#
.SYNOPSIS
    Ensure WSL2 Ubuntu keepalive, Docker Engine, denialsdoctor-postgres (5432), and reacher (8085) are running.
#>
$ErrorActionPreference = "Stop"
$Phase0Root = Split-Path -Parent $PSScriptRoot
$KeepalivePidFile = Join-Path $Phase0Root "data\wsl_keepalive.pid"

# 1. Start hidden WSL keepalive process so Windows never suspends the idle WSL2 distro / Docker containers
$keepaliveRunning = $false
if (Test-Path $KeepalivePidFile) {
    $savedPid = (Get-Content $KeepalivePidFile -Raw -ErrorAction SilentlyContinue).Trim()
    if ($savedPid -match '^\d+$') {
        $proc = Get-Process -Id ([int]$savedPid) -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -eq "wsl") {
            $keepaliveRunning = $true
        }
    }
}
if (-not $keepaliveRunning) {
    $p = Start-Process -FilePath "wsl.exe" -ArgumentList @("-d", "Ubuntu", "--", "sh", "-c", "exec sleep infinity") -WindowStyle Hidden -PassThru
    $p.Id | Set-Content -Path $KeepalivePidFile -Encoding ascii
    Start-Sleep -Seconds 2
}

# 2. Ensure Docker daemon inside WSL2 Ubuntu and start Postgres (+ Reacher if present)
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
wsl -d Ubuntu -u root -- bash -lc "if ! service docker status >/dev/null 2>&1; then service docker start; fi" 2>&1 | Out-Null
$Drive = $Phase0Root.Substring(0, 1).ToLower()
$WslRoot = "/mnt/$Drive" + $Phase0Root.Substring(2).Replace('\', '/')
wsl -d Ubuntu -- bash -lc "cd '$WslRoot' && docker compose up -d postgres && if docker ps -a --format '{{.Names}}' | grep -qx reacher; then docker start reacher >/dev/null 2>&1 || true; fi" 2>&1 | Out-Null
$ErrorActionPreference = $prevEap

# 3. Wait until PostgreSQL accepts connections on 127.0.0.1:5432
$Py = Join-Path $Phase0Root ".venv\Scripts\python.exe"
$ready = $false
for ($i = 0; $i -lt 75; $i++) {
    & $Py -c "import os, psycopg; from dotenv import load_dotenv; load_dotenv(r'$Phase0Root\.env'); psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=2).close()" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $ready = $true
        break
    }
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    throw "PostgreSQL did not become ready on 127.0.0.1:5432 within 75s."
}
Write-Output "Infra ready: Postgres on 127.0.0.1:5432 (WSL keepalive active)."
