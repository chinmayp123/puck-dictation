<#
  Puck control script.
    puckctl start      launch hidden in the background
    puckctl stop       kill the running daemon
    puckctl restart    stop then start (use after calibrating)
    puckctl status     is it alive, and what are the current settings
    puckctl log        tail the log
    puckctl autostart  install/remove the login shortcut
#>
param(
  [Parameter(Position = 0)]
  [ValidateSet('start', 'stop', 'restart', 'status', 'log', 'autostart', 'unautostart')]
  [string]$Action = 'status'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Definition
$Pythonw = Join-Path $Root '.venv\Scripts\pythonw.exe'
$Script = Join-Path $Root 'puck.py'
$LogFile = Join-Path $Root 'puck.log'
$Startup = [Environment]::GetFolderPath('Startup')
$Shortcut = Join-Path $Startup 'Puck.lnk'

function Get-Daemon {
  Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like '*puck.py*' }
}

function Stop-Daemon {
  $procs = Get-Daemon
  if (-not $procs) { Write-Host '  not running'; return }
  foreach ($p in $procs) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch {}
  }
  Write-Host "  stopped ($($procs.Count) process(es))"
}

function Release-Model {
  # Puck pins its polish model in video memory for as long as it runs, and
  # Stop-Process gives it no chance to let go. Ask Ollama directly, best
  # effort: nothing here may stop the daemon from stopping.
  try {
    $cfg = Get-Content (Join-Path $Root 'config.json') -Raw | ConvertFrom-Json
    if (-not $cfg.polish_always) { return }
    $url = if ($cfg.ollama_url) { $cfg.ollama_url } else { 'http://127.0.0.1:11434' }
    $body = @{ model = $cfg.polish_model; keep_alive = 0 } | ConvertTo-Json -Compress
    Invoke-RestMethod -Method Post -Uri ($url.TrimEnd('/') + '/api/generate') `
      -ContentType 'application/json' -Body $body -TimeoutSec 2 | Out-Null
    Write-Host "  released $($cfg.polish_model) from the GPU"
  } catch {}
}

function Start-Daemon {
  if (Get-Daemon) { Write-Host '  already running'; return }
  # pythonw.exe has no console, so its stdout and stderr are not merely hidden -
  # they do not exist. A single print to a stream that is not there kills the
  # process before it can log why, which looks exactly like "failed to start"
  # with an empty log. Redirecting gives the streams somewhere to go, and gives
  # us the traceback when something really does fail. puckctl.sh has always done
  # this; the PowerShell side had not.
  Start-Process -FilePath $Pythonw -ArgumentList $Script -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Root 'puck.out') `
    -RedirectStandardError (Join-Path $Root 'puck.err')
  Start-Sleep -Milliseconds 1500
  if (Get-Daemon) {
    Write-Host '  started (hidden). Model loads in ~5s, then you will hear a chime.'
  } else {
    Write-Host '  failed to start. The reason is in:'
    Write-Host "    $(Join-Path $Root 'puck.err')"
  }
}

switch ($Action) {
  'start' { Start-Daemon }

  'stop' { Stop-Daemon; Release-Model }

  'restart' { Stop-Daemon; Start-Sleep -Milliseconds 600; Start-Daemon }

  'log' {
    if (Test-Path $LogFile) { Get-Content $LogFile -Tail 30 }
    else { Write-Host '  no log yet' }
  }

  'autostart' {
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut($Shortcut)
    $lnk.TargetPath = $Pythonw
    $lnk.Arguments = "`"$Script`""
    $lnk.WorkingDirectory = $Root
    $lnk.WindowStyle = 7
    $lnk.Description = 'Puck local dictation'
    $lnk.Save()
    Write-Host "  autostart installed: $Shortcut"
  }

  'unautostart' {
    if (Test-Path $Shortcut) { Remove-Item $Shortcut -Force; Write-Host '  autostart removed' }
    else { Write-Host '  autostart was not installed' }
  }

  'status' {
    $procs = Get-Daemon
    if ($procs) {
      Write-Host "  RUNNING   pid $($procs.ProcessId -join ', ')" -ForegroundColor Green
    } else {
      Write-Host '  STOPPED' -ForegroundColor Yellow
    }
    $cfgPath = Join-Path $Root 'config.json'
    if (Test-Path $cfgPath) {
      $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
      Write-Host ''
      Write-Host "  hotkey    $($cfg.hotkey)"
      Write-Host "  model     $($cfg.model)"
      $micText = if ($null -ne $cfg.mic) { $cfg.mic } else { 'system default' }
      Write-Host "  mic       $micText"
      Write-Host "  gain      $($cfg.gain)x"
      Write-Host "  vad       $($cfg.vad_threshold)"
    } else {
      Write-Host ''
      Write-Host '  not calibrated yet - run:  calibrate'
    }
    Write-Host ''
    Write-Host "  autostart $(if (Test-Path $Shortcut) { 'enabled' } else { 'disabled' })"
  }
}
