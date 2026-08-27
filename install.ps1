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

# 0x8A15002B - winget's "already installed / no applicable upgrade". Not a failure.
$WingetAlreadyInstalled = -1978335189

function Step($n, $of, $text) { Write-Host "`n[$n/$of] $text" -ForegroundColor Cyan }
function Ok($text)            { Write-Host "      $text" -ForegroundColor DarkGray }
function Warn($text)          { Write-Host "      $text" -ForegroundColor Yellow }

function Fail($text) {
    Write-Host "`n$text`n" -ForegroundColor Red
    Write-Host "Nothing was launched. Fix the problem above and run .\install.ps1 again.`n"
    exit 1
}

# Any terminating error anywhere below lands here, so a failure is reported once, in
# plain language, instead of as a PowerShell stack trace.
trap { Fail $_.Exception.Message }

<#
    Run a native command and treat a non-zero exit code as fatal.

    Two things this has to get right, because the previous version of this script got
    both wrong and reported a broken install as a success:

      * $ErrorActionPreference = "Stop" does NOT apply to native executables in Windows
        PowerShell 5.1 - the shell the README tells people to open. pip can fail
        outright and the script would sail on to create shortcuts for an engine that
        was never installed. The exit code is the only reliable signal.
      * Conversely, text on stderr is not a failure. pip routinely writes warnings
        there, and under "Stop" that can raise NativeCommandError on its own. So the
        preference is relaxed around the call and the exit code alone decides.
#>
function Invoke-Checked([string]$Description, [string]$Exe, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($LASTEXITCODE -ne 0) {
        throw "$Description failed (exit code $LASTEXITCODE). The output above says why."
    }
}

# Same relaxation, but hands back the exit code instead of throwing: winget uses a
# range of non-zero codes that aren't errors, and LM Studio is optional anyway.
function Invoke-Winget([string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & winget @Arguments | Out-Null
    } finally {
        $ErrorActionPreference = $previous
    }
    return $LASTEXITCODE
}

# ---------------------------------------------------------------- 1. Python

Step 1 5 "Checking for Python 3.11"

function Get-PythonVersion([string]$Exe, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $Exe @($Arguments + @("-c", "import sys; print('%d.%d' % sys.version_info[:2])")) 2>$null
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($out | Select-Object -Last 1)
}

function Find-Python311 {
    # The py launcher is the reliable way to pick a specific version on Windows.
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("3.11", "3.12")) {
            if ((Get-PythonVersion "py" @("-$v")) -match "^3\.(11|12)$") {
                return @{ Exe = "py"; Args = @("-$v") }
            }
        }
    }
    foreach ($name in @("python3.11", "python3.12", "python")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ((Get-PythonVersion $cmd.Source @()) -match "^3\.(11|12)$") {
            return @{ Exe = $cmd.Source; Args = @() }
        }
    }
    return $null
}

function Update-PathFromRegistry {
    # winget updates PATH for new shells, not this one. Keep whatever this process
    # already had as well, so nothing that was on PATH a moment ago disappears.
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user    = [Environment]::GetEnvironmentVariable("Path", "User")
    $combined = (@($machine, $user, $env:Path) | Where-Object { $_ }) -join ";"
    # Never trade a working PATH for an empty one: if every source came back empty,
    # something is wrong with the environment and the existing PATH is the better bet.
    if ($combined) { $env:Path = $combined }
}

$python = Find-Python311
if (-not $python) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail @"
Python 3.11 isn't installed, and winget isn't available to install it automatically.

Install Python 3.11 from https://www.python.org/downloads/release/python-3119/
(tick "Add python.exe to PATH"), then run this script again.
"@
    }
    Ok "Not found - installing it with winget (a few minutes)..."
    $code = Invoke-Winget @("install", "--id", "Python.Python.3.11", "--source", "winget",
                            "--accept-package-agreements", "--accept-source-agreements", "--silent")
    if ($code -ne 0 -and $code -ne $WingetAlreadyInstalled) {
        Fail @"
winget couldn't install Python 3.11 (exit code $code).

Install it by hand from https://www.python.org/downloads/release/python-3119/
(tick "Add python.exe to PATH"), then run .\install.ps1 again.
"@
    }

    Update-PathFromRegistry
    $python = Find-Python311
    if (-not $python) {
        Fail @"
Python 3.11 was installed, but this window still can't see it.

Close this window, open a new PowerShell in this folder, and run .\install.ps1 again.
"@
    }
}
$pyVersion = & $python.Exe @($python.Args + @("-c", "import sys; print(sys.version.split()[0])"))
Ok "Using Python $pyVersion"

# ---------------------------------------------------------------- 2. Engine

Step 2 5 "Installing the engine"
Ok "Into $RuntimeDir"

$venvPython = Join-Path $RuntimeDir "Scripts\python.exe"

# A directory left behind by an interrupted run, or one whose base interpreter has since
# been upgraded away, is worse than no venv at all: the old "create it only if the folder
# is missing" test meant every later run reused the broken one and failed identically,
# with deleting the folder by hand as the only way out. --clear rebuilds in place, and
# only when the venv is actually unusable, so a healthy install is never thrown away.
$venvOk = $false
if (Test-Path $venvPython) {
    $venvOk = ((Get-PythonVersion $venvPython @()) -match "^3\.(11|12)$")
}
if (-not $venvOk) {
    if (Test-Path $RuntimeDir) { Ok "Existing install is incomplete - rebuilding it" }
    Invoke-Checked "Creating the environment" $python.Exe ($python.Args + @("-m", "venv", "--clear", $RuntimeDir))
    if (-not (Test-Path $venvPython)) {
        throw "Creating the environment appeared to succeed but produced no $venvPython."
    }
}

Invoke-Checked "Updating pip" $venvPython @("-m", "pip", "install", "--quiet", "--upgrade", "pip", "setuptools", "wheel")

# PyTorch on Windows defaults to the CUDA build, which drags in well over a gigabyte
# of GPU libraries (cuDNN alone is ~740 MB). Everything here runs on the CPU, so the
# CPU-only index is both far smaller and much faster to install.
Ok "Fetching PyTorch (CPU build - skips ~1.5 GB of unused GPU libraries)"
Invoke-Checked "Installing PyTorch" $venvPython @("-m", "pip", "install", "--quiet",
    "--index-url", "https://download.pytorch.org/whl/cpu", "torch", "torchaudio")

# No --upgrade here on purpose: it would let pip replace the CPU torch just installed
# above with the CUDA build from PyPI. pip reinstalls a local directory requirement
# unconditionally anyway, so re-running still picks up source changes.
Ok "Fetching everything else"
Invoke-Checked "Installing the engine" $venvPython @("-m", "pip", "install", "--quiet", "$SourceDir[speaker,llm,gui,pdf]")

# Verify, rather than assume. This is the step whose absence let a failed install end
# with a green "Done" and a shortcut that could only ever produce ImportError.
Ok "Verifying"
$verifyScript = Join-Path $RuntimeDir "_verify_install.py"
$verifySource = @'
import importlib
import os
import pathlib
import sys

import vex_notebook_stt

p = pathlib.Path(vex_notebook_stt.__file__).resolve()
root = pathlib.Path(os.environ["VEX_RUNTIME_DIR"]).resolve()
if root not in p.parents:
    sys.exit("engine resolves to %s, outside the install at %s" % (p, root))

# Import every extra the installer asked for. `--help` alone proves almost nothing:
# typer is a base dependency, so the command line answers perfectly well on an install
# that is missing torch, uvicorn or fpdf2 - and the gap only shows up later, when
# someone presses Record at a competition.
missing = []
for module, extra in (
    ("faster_whisper", "base"),
    ("sounddevice", "base"),
    ("requests", "llm"),
    ("fastapi", "gui"),
    ("uvicorn", "gui"),
    ("fpdf", "pdf"),
    ("torch", "speaker"),
    ("speechbrain", "speaker"),
):
    try:
        importlib.import_module(module)
    except Exception as exc:
        missing.append("%s (from the '%s' extra): %s" % (module, extra, exc))

if missing:
    sys.exit("these parts of the engine did not install:\n  " + "\n  ".join(missing))

import torch

build = "CPU" if torch.version.cuda is None else ("CUDA " + torch.version.cuda)
print("      engine at", p.parent)
print("      torch %s (%s build)" % (torch.__version__, build))
'@
Set-Content -Path $verifyScript -Value $verifySource -Encoding ASCII
$env:VEX_RUNTIME_DIR = $RuntimeDir
Push-Location $env:SystemRoot   # away from the source tree, so imports resolve to the install
try {
    Invoke-Checked "Verifying the install" $venvPython @($verifyScript)
    # Importing the package is not the same as the CLI being runnable: a missing extra
    # only shows up when typer, uvicorn or fpdf2 are actually imported.
    Invoke-Checked "Verifying the command line" $venvPython @("-m", "vex_notebook_stt", "--help")
} finally {
    Pop-Location
    Remove-Item $verifyScript -Force -ErrorAction SilentlyContinue
    Remove-Item Env:\VEX_RUNTIME_DIR -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------- 3. Language model

Step 3 5 "Setting up the draft writer"

function Test-LMStudioInstalled {
    # Mirrors llm_runtime._find_lms. Checking PATH alone was wrong: the `lms` CLI is not
    # on PATH until `lms bootstrap` has been run, so a machine with LM Studio already
    # installed looked bare and got a redundant reinstall.
    $candidates = @()
    if ($env:USERPROFILE) {
        $candidates += (Join-Path $env:USERPROFILE ".lmstudio\bin\lms.exe")
    }
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "LM-Studio\bin\lms.exe")
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\lm-studio\resources\app\.webpack\lms.exe")
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\lm-studio\LM Studio.exe")
    }
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) { return $true }
    }
    return [bool](Get-Command lms -ErrorAction SilentlyContinue)
}

if ($SkipLMStudio) {
    Ok "Skipped. Drafts will use the rule-based writer until LM Studio is installed."
} elseif (Test-LMStudioInstalled) {
    Ok "LM Studio is already installed."
} elseif (Get-Command winget -ErrorAction SilentlyContinue) {
    Ok "Installing LM Studio..."
    # A native command signals failure with an exit code, not an exception, so the
    # try/catch this replaces could never have fired - every outcome printed "Installed."
    $code = Invoke-Winget @("install", "--id", "ElementLabs.LMStudio", "--source", "winget",
                            "--accept-package-agreements", "--accept-source-agreements", "--silent")
    if ($code -eq 0) {
        Ok "Installed. Open it once and download a chat model - 'gemma-3-4b' is a good default."
    } elseif ($code -eq $WingetAlreadyInstalled) {
        Ok "Already installed."
    } else {
        Warn "Couldn't install LM Studio (winget exit code $code)."
        Warn "Get it from https://lmstudio.ai when convenient - drafts use the rule-based writer until then."
    }
} else {
    Warn "winget unavailable - install LM Studio from https://lmstudio.ai when convenient."
}

# ---------------------------------------------------------------- 4. Speech models

Step 4 5 "Downloading the speech models"
if ($SkipModelDownload) {
    Ok "Skipped. They'll download the first time you record."
} else {
    Ok "About 500 MB. Doing it now means the first recording isn't slow."
    Push-Location $env:SystemRoot   # away from the source tree, so imports resolve to the install
    try {
        # Not fatal: without this the models simply download on first use, so a flaky
        # network here shouldn't throw away a working install.
        & $venvPython -m vex_notebook_stt models
        if ($LASTEXITCODE -ne 0) {
            Warn "Couldn't pre-fetch the speech models (exit code $LASTEXITCODE)."
            Warn "Not a problem - they'll download the first time you record."
        }
    } finally {
        Pop-Location
    }
}

# ---------------------------------------------------------------- 5. Shortcuts

Step 5 5 "Creating shortcuts"

$launcher = Join-Path $RuntimeDir "VEX Notebook.cmd"
# %~dp0 is the folder this .cmd sits in, which is also the folder the venv sits in.
# Deriving the interpreter path that way keeps the file pure ASCII: writing the full
# path literally corrupted it for anyone whose Windows account name isn't ASCII
# (LOCALAPPDATA contains the user name, and "Jurgen" came out as "J?rgen").
$launcherBody = @"
@echo off
title VEX Notebook
"%~dp0Scripts\python.exe" -m vex_notebook_stt app
if errorlevel 1 (
    echo.
    echo VEX Notebook stopped with an error. The message above says why.
    pause
)
"@
# cmd.exe reads batch files in the OEM code page, not ANSI and not UTF-8.
$oem = [System.Text.Encoding]::GetEncoding([System.Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage)
[System.IO.File]::WriteAllText($launcher, $launcherBody, $oem)

$shell = New-Object -ComObject WScript.Shell
$made = @()
foreach ($dir in @([Environment]::GetFolderPath("Desktop"),
                   (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))) {
    if (-not $dir -or -not (Test-Path $dir)) { continue }
    $lnk = $shell.CreateShortcut((Join-Path $dir "VEX Notebook.lnk"))
    $lnk.TargetPath       = $launcher
    $lnk.WorkingDirectory = $RuntimeDir
    $lnk.Description      = "Record and write up a VEX build session"
    # Normal, not minimised: the console is where a startup failure prints, and a
    # minimised window that closes on exit shows the user nothing at all.
    $lnk.WindowStyle      = 1
    $lnk.Save()
    $made += $dir
}
if ($made.Count -gt 0) {
    Ok "Added to the Desktop and Start Menu."
} else {
    Warn "Couldn't find the Desktop or Start Menu folder. Start it directly with:"
    Warn "  `"$launcher`""
}

$elapsed = [int]((Get-Date) - $started).TotalSeconds
Write-Host "`nDone in $([int]($elapsed/60))m $($elapsed%60)s." -ForegroundColor Green
Write-Host "Launch 'VEX Notebook' from your Desktop or Start Menu.`n"
