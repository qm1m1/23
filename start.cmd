@echo off
cd /d "%~dp0"
title UAV Insight

if not exist "dji_cloud_config.json" goto run_setup
if not exist "streaming\mosquitto\mosquitto.exe" (
  if not exist "C:\Program Files\mosquitto\mosquitto.exe" (
    if not exist "C:\Program Files (x86)\mosquitto\mosquitto.exe" goto run_setup
  )
)
goto run_app

:run_setup
echo Preparing first-run environment...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deployment\init_computer.ps1"
if errorlevel 1 goto end

:run_app
if exist "UAV Insight.exe" (
  "UAV Insight.exe"
) else if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" run.py
) else (
  python run.py
)

:end
if errorlevel 1 pause
