#!/usr/bin/env bash
# Opens calibrate in a terminal window - it is interactive and needs a console.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PUCK_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3)"
exec "$PY" "$ROOT/calibrate.py" "$@"
