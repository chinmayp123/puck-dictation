#!/usr/bin/env bash
# Puck setup for macOS - the counterpart of setup.cmd/setup.ps1.
#
#   ./setup.sh              detect the machine and install what suits it
#   ./setup.sh --no-mlx     skip mlx-whisper (CPU transcription, ~2.6x slower)
#   ./setup.sh --force      recreate the venv from scratch
#   ./setup.sh --no-link    do not install the puck-* commands into PATH
#
# Safe to re-run. Everything it does is idempotent.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/.venv"
VENV_PY="$VENV/bin/python"
MIN_MINOR=10                      # 3.10, matching setup.ps1
LINK_DIR="${PUCK_LINK_DIR:-/usr/local/bin}"

NO_MLX=0; FORCE=0; NO_LINK=0
for arg in "$@"; do
  case "$arg" in
    --no-mlx)  NO_MLX=1 ;;
    --force)   FORCE=1 ;;
    --no-link) NO_LINK=1 ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then
  B=$'\033[1m'; DIM=$'\033[2m'; GRN=$'\033[32m'; YEL=$'\033[33m'
  RED=$'\033[31m'; CYN=$'\033[36m'; RST=$'\033[0m'
else
  B=""; DIM=""; GRN=""; YEL=""; RED=""; CYN=""; RST=""
fi
say()  { echo "  $*"; }
step() { echo; echo "${CYN}[$1] $2${RST}"; }
die()  { echo; echo "${RED}  $*${RST}"; echo; exit 1; }

echo
echo "${B}  Puck setup${RST}"
echo "${DIM}  local dictation for macOS${RST}"

[ "$(uname -s)" = "Darwin" ] || die "This is the macOS installer. On Windows run setup.cmd instead."

ARCH="$(uname -m)"

# ------------------------------------------------------------------ 1. Python
# Homebrew first. The python3 that ships with the Command Line Tools works, but
# its Tk is the ancient 8.5 Apple bundles, which draws the settings window badly.
step 1 "Looking for Python"

PY=""
for cand in python3.13 python3.12 python3.11 python3.10 python3; do
  command -v "$cand" >/dev/null 2>&1 || continue
  minor="$("$cand" -c 'import sys; print(sys.version_info[1])' 2>/dev/null)" || continue
  major="$("$cand" -c 'import sys; print(sys.version_info[0])' 2>/dev/null)" || continue
  [ "$major" = "3" ] || continue
  if [ "$minor" -lt "$MIN_MINOR" ]; then
    say "${YEL}found $cand (3.$minor) - too old, need 3.$MIN_MINOR or newer${RST}"
    continue
  fi
  PY="$cand"
  say "${GRN}Python 3.$minor  ($(command -v "$cand"))${RST}"
  break
done

[ -n "$PY" ] || die "No suitable Python found (need 3.$MIN_MINOR or newer).

    brew install python@3.12

then run this again."

# tkinter drives the settings window and the onboarding wizard. The puck itself
# is a native NSPanel and does not need it, so this is a warning, not a stop.
if ! "$PY" -c "import tkinter" >/dev/null 2>&1; then
  say "${YEL}this Python has no tkinter${RST}"
  say "${DIM}the puck will run; settings and onboarding will not${RST}"
  say "${DIM}fix with:  brew install python-tk@3.12${RST}"
fi

# -------------------------------------------------------------------- 2. venv
step 2 "Creating the virtual environment"

if [ "$FORCE" = "1" ] && [ -d "$VENV" ]; then
  say "${YEL}removing the existing .venv (--force)${RST}"
  rm -rf "$VENV"
fi

if [ -x "$VENV_PY" ]; then
  say "${DIM}.venv already exists - reusing it${RST}"
else
  "$PY" -m venv "$VENV" || die "Failed to create the virtual environment."
  say "${GRN}created $VENV${RST}"
fi
[ -x "$VENV_PY" ] || die "Expected $VENV_PY but it is not there."

# ---------------------------------------------------------------- 3. backend
# mlx-whisper is Metal, so Apple Silicon only. On Intel it does not just run
# slowly - it has no wheel - and vfwhisper.attempts() keeps cpu/int8 underneath
# either way, so the app still works. It is only ever a speed decision.
step 3 "Choosing the transcription backend"

REQS=("-r" "$ROOT/requirements.txt")
if [ "$NO_MLX" = "1" ]; then
  say "${YEL}skipping mlx-whisper (--no-mlx)${RST}"
  say "${DIM}transcription falls back to cpu/int8, roughly 2.6x slower${RST}"
elif [ "$ARCH" = "arm64" ]; then
  REQS+=("-r" "$ROOT/requirements-macos.txt")
  say "${GRN}Apple Silicon ($ARCH) - installing mlx-whisper for Metal${RST}"
  say "${DIM}measured on an M1: 1.38s vs 3.52s for the same 4s clip${RST}"
else
  say "${YEL}Intel Mac ($ARCH) - no Metal, so no mlx-whisper${RST}"
  say "${DIM}transcription runs on cpu/int8${RST}"
fi

# --------------------------------------------------------------- 4. install
step 4 "Installing dependencies"

"$VENV_PY" -m pip install --upgrade pip --quiet
"$VENV_PY" -m pip install "${REQS[@]}" || die "Dependency installation failed. Scroll up for the reason."
say "${GRN}dependencies installed${RST}"

# ------------------------------------------------------------------ 5. links
# The .sh scripts live here; symlinking them gives macOS the same puck-* verbs
# Windows gets from the .cmd shims on PATH.
step 5 "Registering the puck-* commands"

if [ "$NO_LINK" = "1" ]; then
  say "${DIM}skipped (--no-link)${RST}"
elif [ ! -d "$LINK_DIR" ] || [ ! -w "$LINK_DIR" ]; then
  say "${YEL}$LINK_DIR is not writable - skipping${RST}"
  say "${DIM}run the scripts directly, or:  PUCK_LINK_DIR=~/.local/bin ./setup.sh${RST}"
else
  # Wrappers, not symlinks: puckctl.sh dispatches on its first argument, not on
  # the name it was invoked by, so a symlinked puck-start would arrive with no
  # argument at all and print usage.
  made=0
  for verb in start stop restart status log; do
    printf '#!/bin/sh\nexec "%s" %s "$@"\n' "$ROOT/puckctl.sh" "$verb" \
      > "$LINK_DIR/puck-$verb" && chmod +x "$LINK_DIR/puck-$verb" \
      && made=$((made + 1))
  done
  for name in calibrate mictest; do
    printf '#!/bin/sh\nexec "%s" "$@"\n' "$ROOT/$name.sh" \
      > "$LINK_DIR/$name" && chmod +x "$LINK_DIR/$name" && made=$((made + 1))
  done
  say "${GRN}installed $made commands into $LINK_DIR${RST}"
fi

# ------------------------------------------------------------ 6. permissions
# The one thing an installer cannot do for you. Both grants are per-program and
# attach to the terminal, not to Python, and a running process never picks up a
# new grant - which is why this check is worth making loudly, before first run.
step 6 "Checking macOS permissions"

if "$VENV_PY" -c "import vfplatform, sys; sys.exit(0 if vfplatform.accessibility_ok() else 1)" 2>/dev/null; then
  say "${GRN}Accessibility is granted${RST}"
else
  say "${YEL}Accessibility is NOT granted${RST}"
  echo
  "$VENV_PY" -c "import vfplatform; print(vfplatform.PERMISSION_HELP)" 2>/dev/null | sed 's/^/  /'
fi

# ----------------------------------------------------------------- 7. verify
step 7 "Verifying the install"

if "$VENV_PY" "$ROOT/tests.py" >/dev/null 2>&1; then
  say "${GRN}imports and regression tests pass${RST}"
else
  say "${YEL}the regression tests did not pass - the install may be incomplete${RST}"
  say "${DIM}see them in full with:  .venv/bin/python tests.py${RST}"
fi

echo
echo "${GRN}  Setup complete.${RST}"
echo
echo "${B}  Next:${RST}"
echo "    ./puckctl.sh start     launch it (first run walks you through setup)"
echo "    ./puckctl.sh status    check it is alive"
echo "    ./puckctl.sh log       see what it transcribed"
echo
echo "${DIM}  On first launch it downloads the model weights, then opens a${RST}"
echo "${DIM}  three-step wizard: pick a mic, read four sentences, pick a hotkey.${RST}"
echo
