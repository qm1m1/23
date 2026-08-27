@echo off
cd /d "%~dp0"
title UAV Insight - DJI Cloud
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deployment\configure_dji_cloud.ps1"
pause
