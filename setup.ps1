<#
  Puck setup - creates the venv, installs dependencies, registers PATH.

    setup             detect the GPU and install the matching dependency set
    setup -Cpu        force the CPU-only install even on an NVIDIA machine
    setup -NoPath     skip adding this folder to PATH
    setup -Force      recreate the venv from scratch

  Safe to re-run. Everything it does is idempotent.
#>
param(
  [switch]$Cpu,
  [switch]$NoPath,
  [switch]$Force
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Definition
$Venv = Join-Path $Root '.venv'
$VenvPy = Join-Path $Venv 'Scripts\python.exe'
$MinPython = [version]'3.10'

function Say($msg, $colour = 'Gray') { Write-Host "  $msg" -ForegroundColor $colour }
function Step($n, $msg) { Write-Host ''; Write-Host "[$n] $msg" -ForegroundColor Cyan }
function Die($msg) { Write-Host ''; Write-Host "  $msg" -ForegroundColor Red; Write-Host ''; exit 1 }

Write-Host ''
Write-Host '  Puck setup' -ForegroundColor White
Write-Host '  local dictation for Windows' -ForegroundColor DarkGray

# ---------------------------------------------------------------- 1. Python
# The launcher (py.exe) is preferred over bare `python` because the Store's
# python.exe stub is on PATH by default and does nothing but open the Store.
Step 1 'Looking for Python'

function Test-Python($exe, $prefix) {
  try {
    $out = & $exe @prefix -c "import sys;print('%d.%d' % sys.version_info[:2])"
    if ($LASTEXITCODE -ne 0) { return $null }
    return [version]$out.Trim()
  } catch { return $null }
}

$candidates = @(
  @{ Exe = 'py';     Args = @('-3.12') },
  @{ Exe = 'py';     Args = @('-3') },
  @{ Exe = 'python'; Args = @() }
)

$py = $null
foreach ($c in $candidates) {
  if (-not (Get-Command $c.Exe -ErrorAction SilentlyContinue)) { continue }
  $ver = Test-Python $c.Exe $c.Args
  if ($null -eq $ver) { continue }
  if ($ver -lt $MinPython) {
    Say "found Python $ver - too old, need $MinPython or newer" 'Yellow'
    continue
  }
  $py = $c
  Say "Python $ver  ($($c.Exe) $($c.Args -join ' '))" 'Green'
  break
}

if ($null -eq $py) {
  Die @"
No suitable Python found (need $MinPython or newer).

Install it from https://www.python.org/downloads/ and tick
"Add python.exe to PATH" during setup, then run this again.
"@
}

# tkinter ships with Python but some minimal installs omit it, and the failure
# it produces later is confusing - so check now, while the message can be clear.
try {
  & $py.Exe @($py.Args) -c "import tkinter" | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'no tkinter' }
} catch {
  Die @"
This Python has no tkinter, which the whole UI is built on.

Reinstall Python from python.org (the official installer includes it)
rather than using a minimal or embedded build.
"@
}

# ------------------------------------------------------------------ 2. venv
Step 2 'Creating the virtual environment'

if ($Force -and (Test-Path $Venv)) {
  Say 'removing the existing .venv (-Force)' 'Yellow'
  Remove-Item $Venv -Recurse -Force
}

if (Test-Path $VenvPy) {
  Say '.venv already exists - reusing it' 'DarkGray'
} else {
  & $py.Exe @($py.Args) -m venv $Venv
  if ($LASTEXITCODE -ne 0) { Die 'Failed to create the virtual environment.' }
  Say "created $Venv" 'Green'
}

if (-not (Test-Path $VenvPy)) { Die "Expected $VenvPy but it is not there." }

# ------------------------------------------------------------------- 3. GPU
# The nvidia-* wheels are ~2GB and are not declared by faster-whisper, so this
# choice has to be made explicitly. Getting it wrong is not an error, just a
# silent 15x slowdown - puck.py falls back to cpu/int8 without complaint.
Step 3 'Choosing the dependency set'

$hasNvidia = $false
if (-not $Cpu) {
  if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    try {
      & nvidia-smi | Out-Null
      if ($LASTEXITCODE -eq 0) { $hasNvidia = $true }
    } catch { $hasNvidia = $false }
  }
}

if ($Cpu) {
  $reqFile = 'requirements.txt'
  Say 'CPU-only install (-Cpu)' 'Yellow'
} elseif ($hasNvidia) {
  $reqFile = 'requirements-cuda.txt'
  Say 'NVIDIA GPU detected - installing the CUDA build' 'Green'
  Say 'this pulls ~2GB of CUDA libraries and will take a few minutes' 'DarkGray'
} else {
  $reqFile = 'requirements.txt'
  Say 'no NVIDIA GPU found - installing the CPU build' 'Yellow'
  Say 'the app will work, but transcription is roughly 15x slower' 'DarkGray'
}

# --------------------------------------------------------------- 4. install
Step 4 'Installing dependencies'

& $VenvPy -m pip install --upgrade pip --quiet
& $VenvPy -m pip install -r (Join-Path $Root $reqFile)
if ($LASTEXITCODE -ne 0) { Die 'Dependency installation failed. Scroll up for the reason.' }
Say 'dependencies installed' 'Green'

# ------------------------------------------------------------------ 5. PATH
# The puck-* commands are .cmd shims in this folder, so the folder has to be
# on PATH for them to work from an arbitrary terminal.
#
# Read and write the User scope only. The combined value that $env:Path holds
# includes the Machine entries, and writing that back into User duplicates the
# whole system path into the user's - a mess that is tedious to undo. setx is
# avoided for the same class of reason: it truncates at 1024 characters.
Step 5 'Registering the puck-* commands'

if ($NoPath) {
  Say 'skipped (-NoPath)' 'DarkGray'
} else {
  $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
  if ($null -eq $userPath) { $userPath = '' }
  $entries = $userPath -split ';' | Where-Object { $_ -ne '' }
  $already = $entries | Where-Object { $_.TrimEnd('\') -ieq $Root.TrimEnd('\') }

  if ($already) {
    Say 'already on PATH' 'DarkGray'
  } else {
    $newPath = (@($entries) + $Root) -join ';'
    [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
    Say "added $Root to your user PATH" 'Green'
    Say 'open a NEW terminal before the puck-* commands work' 'Yellow'
  }
}

# --------------------------------------------------------------- 6. shortcut
# Everything else here is a terminal command, which is no use when the answer
# to "how do I start it" should be "click the thing". The icon is generated
# rather than committed: vfmark is the only drawing of the mark, and a checked
# in .ico would be a second one, free to drift.
Step 6 'Adding Puck to the Start Menu'

$Pythonw = Join-Path $Venv 'Scripts\pythonw.exe'
$IconPath = Join-Path $Root 'puck.ico'
$Programs = Join-Path ([Environment]::GetFolderPath('ApplicationData')) 'Microsoft\Windows\Start Menu\Programs'
$MenuLink = Join-Path $Programs 'Puck.lnk'

try {
  & $VenvPy (Join-Path $Root 'vfmark.py') $IconPath | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'icon generation failed' }
  # A single square image as well, for key editors like Ulanzi Studio or the
  # Stream Deck app, which take a PNG rather than an .ico.
  & $VenvPy (Join-Path $Root 'vfmark.py') (Join-Path $Root 'puck.png') | Out-Null

  $ws = New-Object -ComObject WScript.Shell
  $lnk = $ws.CreateShortcut($MenuLink)
  # pythonw, not python: the daemon has no console, and a shortcut that opened
  # one would leave a dead black window on screen for as long as Puck ran.
  $lnk.TargetPath = $Pythonw
  $lnk.Arguments = '"' + (Join-Path $Root 'puck.py') + '"'
  $lnk.WorkingDirectory = $Root
  $lnk.Description = 'Puck - local dictation'
  $lnk.IconLocation = "$IconPath,0"
  $lnk.Save()
  Say 'Start Menu shortcut created - search for Puck' 'Green'
} catch {
  Say "could not create the shortcut ($($_.Exception.Message))" 'Yellow'
  Say 'not fatal - the puck-* commands still work' 'DarkGray'
}

# ------------------------------------------------------------------ 7. check
Step 7 'Verifying the install'

& $VenvPy (Join-Path $Root 'tests.py')
if ($LASTEXITCODE -ne 0) {
  Say 'the regression tests did not pass - the install may be incomplete' 'Yellow'
} else {
  Say 'imports and regression tests pass' 'Green'
}

# ------------------------------------------------------------------- done
Write-Host ''
Write-Host '  Setup complete.' -ForegroundColor Green
Write-Host ''
Write-Host '  Next:' -ForegroundColor White
Write-Host '    Start Menu        search "Puck" and press enter'
Write-Host '    puck-start        the same, from a terminal'
Write-Host '    puck-status       check it is alive'
Write-Host '    puck-log          see what it transcribed'
Write-Host ''
Write-Host '  On first launch it downloads ~1.6GB of model weights, then'
Write-Host '  opens a three-step wizard: pick a mic, read four sentences,'
Write-Host '  choose a hotkey.' -ForegroundColor DarkGray
if (-not $hasNvidia -and -not $Cpu) {
  Write-Host ''
  Write-Host '  Note: no GPU here, so config defaults to device "cuda" and' -ForegroundColor DarkGray
  Write-Host '  falls back to cpu/int8 on first load. That is expected.' -ForegroundColor DarkGray
}
Write-Host ''
