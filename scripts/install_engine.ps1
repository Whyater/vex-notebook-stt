# Installs the VEX Notebook engine on Windows.
#
# Usage (in PowerShell, from the project folder):
#     .\scripts\install_engine.ps1
#
# Installs into %LOCALAPPDATA%\VEXNotebook\engine rather than running from the source
# tree, matching the macOS layout and keeping the runtime independent of where you
# keep the code.
$ErrorActionPreference = "Stop"

$SourceDir  = Split-Path -Parent $PSScriptRoot
$RuntimeDir = Join-Path $env:LOCALAPPDATA "VEXNotebook\engine"

function Find-Python {
    foreach ($candidate in @("py -3.11", "python3.11", "python")) {
        $parts = $candidate.Split(" ")
        $exe = Get-Command $parts[0] -ErrorAction SilentlyContinue
        if (-not $exe) { continue }
        $verArgs = @()
        if ($parts.Count -gt 1) { $verArgs += $parts[1] }
        $verArgs += @("-c", "import sys; print('%d.%d' % sys.version_info[:2])")
        $version = & $exe.Source @verArgs 2>$null
        if ($version -match "^3\.(11|12)$") {
            return @{ Exe = $exe.Source; Args = @($parts | Select-Object -Skip 1) }
        }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Error @"
No suitable Python found. Install Python 3.11 or 3.12 from python.org or the
Microsoft Store, make sure "Add python.exe to PATH" is ticked, then run this again.
"@
}

Write-Host "Installing engine from $SourceDir"
Write-Host "                   to $RuntimeDir"

if (-not (Test-Path $RuntimeDir)) {
    & $python.Exe @($python.Args + @("-m", "venv", $RuntimeDir))
}

$venvPython = Join-Path $RuntimeDir "Scripts\python.exe"
& $venvPython -m pip install --quiet --upgrade pip
# Deliberately not an editable install: the runtime must not depend on the source tree.
& $venvPython -m pip install --quiet --upgrade "$SourceDir[speaker,llm,gui,pdf]"

Write-Host "Verifying..."
Push-Location $env:SystemRoot
try {
    & $venvPython -c "import vex_notebook_stt, pathlib; print('  installed at', pathlib.Path(vex_notebook_stt.__file__).parent)"
} finally {
    Pop-Location
}

$launcher = Join-Path ([Environment]::GetFolderPath("Desktop")) "VEX Notebook.cmd"
@"
@echo off
title VEX Notebook
"$venvPython" -m vex_notebook_stt app
"@ | Set-Content -Path $launcher -Encoding ASCII

Write-Host ""
Write-Host "Done. A 'VEX Notebook' shortcut is on your Desktop -- double-click it to start."
