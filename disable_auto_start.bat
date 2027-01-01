@echo off
chcp 65001 >nul
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "LaptopPowerMonitor" /f >nul 2>&1
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\LaptopPowerMonitor.lnk"
if exist "%LNK%" del /f /q "%LNK%"
echo Auto-start removed successfully (Registry Run key and Startup shortcut).
echo Note: Any currently running background monitor stops on next reboot (or end pythonw.exe in Task Manager).
pause
