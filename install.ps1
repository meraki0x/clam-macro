# Installs Clam Macro for the current user so Windows search finds it.
#   powershell -ExecutionPolicy Bypass -File .\install.ps1            (after a build)
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -Source X  (another exe)
# Uninstall: delete %LOCALAPPDATA%\Programs\ClamMacro and the "Clam Macro" Start menu shortcut.
param([string]$Source = (Join-Path $PSScriptRoot 'dist\ClamMacro.exe'))
$ErrorActionPreference = 'Stop'

$dir = Join-Path $env:LOCALAPPDATA 'Programs\ClamMacro'
$exe = Join-Path $dir 'ClamMacro.exe'
if (-not (Test-Path $Source)) { throw "No build found at $Source. Build first." }
if (Get-Process ClamMacro -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
    throw 'The installed Clam Macro is running. Quit it from its tray icon (right-click > Quit), then run this again.'
}

New-Item -ItemType Directory -Force $dir | Out-Null
Copy-Item $Source $exe -Force

$lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Clam Macro.lnk'
$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath = $exe
$s.WorkingDirectory = $dir
$s.IconLocation = "$exe,0"
$s.Description = 'Clam Macro - Roblox combat input helper'
$s.Save()

ie4uinit.exe -show   # refresh Windows' icon cache so the new icon shows right away
Write-Host "Installed $exe"
Write-Host "Start menu shortcut: $lnk  (search 'Clam Macro')"
