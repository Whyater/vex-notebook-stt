<#
    VEX Notebook - Windows installer.

    Run this once, from PowerShell, in the folder you cloned:

        .\install.ps1

    It installs everything needed: Python, the engine, a language model, the speech
    models, and a Start Menu shortcut. Nothing else to download by hand.

    Options:
        -SkipModelDownload   don't pre-fetch the speech models (they download on first use)
        -SkipLMStudio        don't install LM Studio (drafts fall back to a rule-based writer)
#>
[CmdletBinding()]
param(
    [switch]$SkipModelDownload,
    [switch]$SkipLMStudio
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # a visible progress bar makes downloads much slower

$SourceDir  = $PSScriptRoot
$RuntimeDir = Join-Path $env:LOCALAPPDATA "VEXNotebook\engine"
$started    = Get-Date

function Step($n, $of, $text) { Write-Host "`n[$n/$of] $text" -ForegroundColor Cyan }
function Ok($text)            { Write-Host "      $text" -ForegroundColor DarkGray }

# ---------------------------------------------------------------- 1. Python

Step 1 5 "Checking for Python 3.11"

function Find-Python311 {
    # The py launcher is the reliable way to pick a specific version on Windows.
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("3.11", "3.12")) {
            & py "-$v" -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) { return @{ Exe = "py"; Args = @("-$v") } }
        }
    }
    foreach ($name in @("python3.11", "python3.12", "python")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        $ver = & $cmd.Source -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($ver -match "^3\.(11|12)$") { return @{ Exe = $cmd.Source; Args = @() } }
    }
    return $null
}

$python = Find-Python311
if (-not $python) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Error @"
Python 3.11 isn't installed, and winget isn't available to install it automatically.

Install Python 3.11 from https://www.python.org/downloads/release/python-3119/
(tick "Add python.exe to PATH"), then run this script again.
"@
    }
    Ok "Not found - installing it with winget (a few minutes)..."
    winget install --id Python.Python.3.11 --source winget `
        --accept-package-agreements --accept-source-agreements --silent | Out-Null

    # winget updates PATH for new shells, not this one.
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
    $python = Find-Python311
    if (-not $python) {
        Write-Error "Python was installed but isn't on PATH yet. Close this window, open a new PowerShell, and run .\install.ps1 again."
    }
}
$pyVersion = & $python.Exe @($python.Args + @("-c", "import sys; print(sys.version.split()[0])"))
Ok "Using Python $pyVersion"

# ---------------------------------------------------------------- 2. Engine

Step 2 5 "Installing the engine"
Ok "Into $RuntimeDir"

if (-not (Test-Path $RuntimeDir)) {
    & $python.Exe @($python.Args + @("-m", "venv", $RuntimeDir))
}
$venvPython = Join-Path $RuntimeDir "Scripts\python.exe"

& $venvPython -m pip install --quiet --upgrade pip setuptools wheel

# PyTorch on Windows defaults to the CUDA build, which drags in well over a gigabyte
# of GPU libraries (cuDNN alone is ~740 MB). Everything here runs on the CPU, so the
# CPU-only index is both far smaller and much faster to install.
Ok "Fetching PyTorch (CPU build - skips ~1.5 GB of unused GPU libraries)"
& $venvPython -m pip install --quiet --index-url https://download.pytorch.org/whl/cpu torch torchaudio

Ok "Fetching everything else"
& $venvPython -m pip install --quiet "$SourceDir[speaker,llm,gui,pdf]"

# ---------------------------------------------------------------- 3. Language model

Step 3 5 "Setting up the draft writer"
if ($SkipLMStudio) {
    Ok "Skipped. Drafts will use the rule-based writer until LM Studio is installed."
} elseif (Get-Command lms -ErrorAction SilentlyContinue) {
    Ok "LM Studio is already installed."
} elseif (Get-Command winget -ErrorAction SilentlyContinue) {
    Ok "Installing LM Studio..."
    try {
        winget install --id ElementLabs.LMStudio --source winget `
            --accept-package-agreements --accept-source-agreements --silent | Out-Null
        Ok "Installed. Open it once and download a chat model - 'gemma-3-4b' is a good default."
    } catch {
        Ok "Couldn't install automatically. Get it from https://lmstudio.ai when convenient."
    }
} else {
    Ok "winget unavailable - install LM Studio from https://lmstudio.ai when convenient."
}

# ---------------------------------------------------------------- 4. Speech models

Step 4 5 "Downloading the speech models"
if ($SkipModelDownload) {
    Ok "Skipped. They'll download the first time you record."
} else {
    Ok "About 500 MB. Doing it now means the first recording isn't slow."
    Push-Location $env:SystemRoot   # away from the source tree, so imports resolve to the install
    try { & $venvPython -m vex_notebook_stt models } finally { Pop-Location }
}

# ---------------------------------------------------------------- 5. Shortcuts

Step 5 5 "Creating shortcuts"

$launcher = Join-Path $RuntimeDir "VEX Notebook.cmd"
@"
@echo off
title VEX Notebook
"$venvPython" -m vex_notebook_stt app
"@ | Set-Content -Path $launcher -Encoding ASCII

$shell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Desktop"),
                   (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))) {
    if (-not (Test-Path $dir)) { continue }
    $lnk = $shell.CreateShortcut((Join-Path $dir "VEX Notebook.lnk"))
    $lnk.TargetPath       = $launcher
    $lnk.WorkingDirectory = $RuntimeDir
    $lnk.Description      = "Record and write up a VEX build session"
    $lnk.WindowStyle      = 7          # start minimised; the interface opens in a browser
    $lnk.Save()
}
Ok "Added to the Desktop and Start Menu."

$elapsed = [int]((Get-Date) - $started).TotalSeconds
Write-Host "`nDone in $([int]($elapsed/60))m $($elapsed%60)s." -ForegroundColor Green
Write-Host "Launch 'VEX Notebook' from your Desktop or Start Menu.`n"
