@echo off
setlocal
title Puck microphone test
"%~dp0.venv\Scripts\python.exe" "%~dp0mictest.py"
echo.
pause
