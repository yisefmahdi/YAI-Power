@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "VBS=%~dp0run_silent.vbs"
echo Enabling automatic startup for Laptop Power Monitor...
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "LaptopPowerMonitor" /t REG_SZ /d "wscript.exe \"%VBS%\"" /f >nul
if %ERRORLEVEL% NEQ 0 (
  echo [Error] Failed to register auto-start in Windows Registry.
  pause
  exit /b 1
)
powershell -NoProfile -Command "$st = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\LaptopPowerMonitor.lnk'; if (Test-Path -LiteralPath $st) { Remove-Item -LiteralPath $st -Force -ErrorAction SilentlyContinue }"
wscript.exe "%VBS%"
echo Done! The monitor now runs silently after every reboot and auto-opens when you plug in the charger.
pause
