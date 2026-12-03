@echo off
rem Puck setup - creates the venv, installs dependencies, registers PATH.
rem Safe to re-run.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
if errorlevel 1 pause
