@echo off
cd /d "%~dp0"
title UAV Insight Restart
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" restart.py
) else (
  python restart.py
)
if errorlevel 1 pause
