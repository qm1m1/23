@echo off
cd /d "%~dp0"
title UAV Insight - Connect RC Hotspot
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" connect_hotspot.py
) else (
  python connect_hotspot.py
)
if errorlevel 1 pause
