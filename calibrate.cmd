@echo off
setlocal
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
title Puck calibration
"%~dp0.venv\Scripts\python.exe" "%~dp0calibrate.py" %*
echo.
pause
