@echo off
setlocal
title Puck self-test
"%~dp0.venv\Scripts\python.exe" "%~dp0selftest.py"
echo.
pause
