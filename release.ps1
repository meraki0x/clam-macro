# Publishes a new Clam Macro version to GitHub, so every copy's Update button finds it.
#   1. Bump VERSION in clam_macro.py (e.g. 1.0.0 -> 1.0.1)
#   2. powershell -ExecutionPolicy Bypass -File .\release.ps1 [-Notes "what changed"]
# Needs: Python + PyInstaller, git, and the GitHub CLI logged in (gh auth login).
param([string]$Notes = '')
# native tools report through exit codes below; 'Stop' would make PowerShell 5.1 die on their stderr
$ErrorActionPreference = 'Continue'
Set-Location $PSScriptRoot

$v = (Select-String -Path clam_macro.py -Pattern '^VERSION = "([\d.]+)"').Matches[0].Groups[1].Value
if (-not $v) { throw 'VERSION not found in clam_macro.py' }
gh release view "v$v" *> $null
if ($LASTEXITCODE -eq 0) { throw "v$v is already released. Bump VERSION in clam_macro.py first." }

python clam_macro.py --selftest
if ($LASTEXITCODE) { throw 'Self-test failed' }
python -m PyInstaller --noconfirm --onefile --windowed --name ClamMacro --icon assets/clam.ico --add-data "assets;assets" --exclude-module numpy --exclude-module PIL._avif --exclude-module PIL._webp --exclude-module PIL._imagingcms clam_macro.py
if ($LASTEXITCODE) { throw 'Build failed' }
Remove-Item -Recurse -Force build, ClamMacro.spec

git add -A
git diff --cached --quiet
if ($LASTEXITCODE) { git commit -m "v$v" }
git push
if ($LASTEXITCODE) { throw 'git push failed' }

if (-not $Notes) { $Notes = "Clam Macro v$v" }
gh release create "v$v" dist\ClamMacro.exe --title "Clam Macro v$v" --notes $Notes
if ($LASTEXITCODE) { throw 'Release failed' }
Write-Host "Released v$v. Every copy can now update from its Update button."
