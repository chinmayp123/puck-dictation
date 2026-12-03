@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0puckctl.ps1" restart %*
