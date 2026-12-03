@echo off
setlocal
title Puck tests
"%~dp0.venv\Scripts\python.exe" "%~dp0tests.py"
echo.
pause
