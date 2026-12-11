<#
.SYNOPSIS
    Create the Desktop shortcut "DenialsDoctor Console" pointing to http://localhost:3000 launcher.
#>
$ErrorActionPreference = "Stop"
$Phase0Root = Split-Path -Parent $PSScriptRoot
$OpenScript = Join-Path $PSScriptRoot "open_console.ps1"
$DesktopDir = [Environment]::GetFolderPath("Desktop")
if (-not $DesktopDir) {
    $DesktopDir = Join-Path $env:USERPROFILE "Desktop"
}
$ShortcutPath = Join-Path $DesktopDir "DenialsDoctor Console.lnk"

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = "powershell.exe"
$Shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$OpenScript`""
$Shortcut.WorkingDirectory = $Phase0Root
$Shortcut.Description = "Start DenialsDoctor Console (backend + UI) if needed and open http://localhost:3000"
$Shortcut.WindowStyle = 7
$Shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
$Shortcut.Save()

Write-Output "Created Desktop shortcut: $ShortcutPath -> $OpenScript"
