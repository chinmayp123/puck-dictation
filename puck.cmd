@echo off
rem Puck launcher - local dictation daemon.
rem Run this, then tap Ctrl+Alt+Space anywhere in Windows to dictate.
setlocal
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
title Puck - local dictation
"%~dp0.venv\Scripts\python.exe" "%~dp0puck.py" %*
if errorlevel 1 (
  echo.
  echo Puck exited with an error. Press any key to close.
  pause >nul
)
