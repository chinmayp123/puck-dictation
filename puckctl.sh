#!/usr/bin/env bash
# Puck control script - the macOS counterpart of puckctl.ps1.
#
#   ./puckctl.sh start       launch in the background
#   ./puckctl.sh stop        kill the running daemon
#   ./puckctl.sh restart     stop then start (use after calibrating)
#   ./puckctl.sh status      is it alive, what settings, did it ever work
#   ./puckctl.sh log         tail the log
#   ./puckctl.sh autostart   install/remove the login agent
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$ROOT/puck.py"
LOGFILE="$ROOT/puck.log"
PLIST="$HOME/Library/LaunchAgents/com.puck.daemon.plist"

# $PUCK_PYTHON wins so a venv somewhere else can still drive this.
PY="${PUCK_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3 || true)"

# The bracket stops pgrep matching its own command line. It also hid this line
# from the rename that turned voiceflow.py into puck.py - the string was never
# contiguous - so stop, status and restart all silently found nothing.
daemon_pids() { pgrep -f "[p]uck.py" 2>/dev/null; }

stop_daemon() {
  local pids; pids="$(daemon_pids)"
  if [ -z "$pids" ]; then echo "  not running"; return; fi
  # shellcheck disable=SC2086
  kill $pids 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 0.2; [ -z "$(daemon_pids)" ] && break
  done
  pids="$(daemon_pids)"
  # shellcheck disable=SC2086
  [ -n "$pids" ] && kill -9 $pids 2>/dev/null
  echo "  stopped"
}

start_daemon() {
  if [ -n "$(daemon_pids)" ]; then echo "  already running"; return; fi
  if [ ! -x "$PY" ]; then
    echo "  no python found. Create the venv:"
    echo "      python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-macos.txt"
    return 1
  fi
  ( cd "$ROOT" && nohup "$PY" "$SCRIPT" >>"$ROOT/puck.out" 2>&1 & )
  sleep 1.5
  if [ -n "$(daemon_pids)" ]; then
    echo "  started. The model loads in ~5s, then you will hear a chime."
  else
    echo "  failed to start - check the log:  ./puckctl.sh log"
  fi
}

case "${1:-status}" in
  start)   start_daemon ;;
  stop)    stop_daemon ;;
  restart) stop_daemon; sleep 0.6; start_daemon ;;
  log)     [ -f "$LOGFILE" ] && tail -30 "$LOGFILE" || echo "  no log yet" ;;

  autostart)
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.puck.daemon</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>$SCRIPT</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>$ROOT/puck.out</string>
</dict>
</plist>
PLISTEOF
    launchctl unload "$PLIST" 2>/dev/null
    launchctl load "$PLIST" 2>/dev/null
    echo "  autostart installed: $PLIST"
    echo "  NOTE: a launchd agent inherits no Accessibility grant of its own."
    echo "  If the hotkey stops working at login, grant it to the agent too." ;;

  unautostart)
    if [ -f "$PLIST" ]; then
      launchctl unload "$PLIST" 2>/dev/null; rm -f "$PLIST"; echo "  autostart removed"
    else echo "  autostart was not installed"; fi ;;

  status)
    pids="$(daemon_pids)"
    if [ -n "$pids" ]; then echo "  RUNNING   pid $(echo "$pids" | tr '\n' ' ')"
    else echo "  STOPPED"; fi
    echo
    if [ -f "$ROOT/config.json" ]; then
      "$PY" - "$ROOT/config.json" <<'PYEOF'
import json, sys
c = json.load(open(sys.argv[1]))
print(f"  hotkey    {c.get('hotkey')}")
print(f"  model     {c.get('model')}")
print(f"  mic       {c.get('mic') if c.get('mic') is not None else 'system default'}")
print(f"  gain      {c.get('gain')}x")
print(f"  vad       {c.get('vad_threshold')}")
PYEOF
    else
      echo "  not calibrated yet - run:  ./calibrate.sh"
    fi
    echo
    # The question this answers: has it ever actually delivered text?
    if [ -f "$LOGFILE" ]; then
      last="$(grep -E '^\[[0-9:]+\] [0-9.]+s -> [0-9.]+s' "$LOGFILE" | tail -1)"
      n="$(grep -cE '^\[[0-9:]+\] [0-9.]+s -> [0-9.]+s' "$LOGFILE")"
      if [ -n "$last" ]; then
        echo "  dictations $n"
        echo "  last      $last"
      else
        echo "  dictations 0 - nothing has been transcribed and pasted yet."
        echo "  Hold the hotkey, say a sentence, let go, then check again."
      fi
    fi
    echo
    [ -f "$PLIST" ] && echo "  autostart enabled" || echo "  autostart disabled" ;;

  *) echo "usage: ./puckctl.sh {start|stop|restart|status|log|autostart|unautostart}"; exit 2 ;;
esac
