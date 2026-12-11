<#
.SYNOPSIS
    Register Windows Task Scheduler autostart job to keep WSL2 Postgres and Console Backend/APScheduler alive.
    Supports dual trigger: AtStartup (S4U, runs whether user is logged on or not) + AtLogOn (backup).
#>
param(
    [switch]$RequireStartupS4U
)
$ErrorActionPreference = "Stop"
$Phase0Root = Split-Path -Parent $PSScriptRoot
$StartScript = Join-Path $PSScriptRoot "start_console_backend.ps1"
$TaskName = "DenialsDoctorConsoleAutostart"

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$StartScript`"" `
    -WorkingDirectory $Phase0Root

$LogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

if ($IsAdmin) {
    $StartupTrigger = New-ScheduledTaskTrigger -AtStartup
    $Principal = New-ScheduledTaskPrincipal `
        -UserId "$env:USERDOMAIN\$env:USERNAME" `
        -LogonType S4U `
        -RunLevel Highest
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $Action `
        -Trigger @($StartupTrigger, $LogonTrigger) `
        -Principal $Principal `
        -Settings $Settings `
        -Description "Starts WSL2 Docker Postgres/Reacher and DenialsDoctor APScheduler backend at boot (S4U) and logon." `
        -Force | Out-Null
    $mode = "AtStartup+AtLogOn (S4U pre-login enabled)"
}
else {
    if ($RequireStartupS4U) {
        throw "Administrator privileges required to register -AtStartup with -LogonType S4U (Run whether user is logged on or not)."
    }
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $Action `
        -Trigger $LogonTrigger `
        -Settings $Settings `
        -Description "Starts WSL2 Docker Postgres/Reacher and DenialsDoctor APScheduler backend at logon (run as Admin for AtStartup S4U)." `
        -Force | Out-Null
    $mode = "AtLogOn-only (non-Admin fallback; run install_autostart.ps1 in elevated PowerShell for AtStartup+S4U)"
}

$info = Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State, @{n='Triggers';e={$_.Triggers.Count}}
Write-Output ("Registered Scheduled Task [$mode]: " + ($info | ConvertTo-Json -Compress))
