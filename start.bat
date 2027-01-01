@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Laptop Power & Electricity Cost Monitor
echo Starting Laptop Power Monitor...
python "%~dp0server.py"
if %ERRORLEVEL% NEQ 0 (
  echo.
  echo [Error] Could not start server.py. Make sure Python 3 is installed with flask and psutil.
  pause
)
