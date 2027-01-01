@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Building YAI Power standalone Windows executable...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "YAI Power" ^
  --icon "%~dp0app.ico" ^
  --version-file "%~dp0version_info.txt" ^
  --add-data "%~dp0templates;templates" ^
  --add-data "%~dp0static;static" ^
  --workpath "%~dp0_build_tmp" ^
  --specpath "%~dp0_build_tmp" ^
  --distpath "%~dp0dist" ^
  "%~dp0server.py"
if %ERRORLEVEL% NEQ 0 (
  echo [Error] Build failed. Ensure PyInstaller is installed: pip install pyinstaller
  pause
  exit /b 1
)
rmdir /s /q "%~dp0_build_tmp" >nul 2>&1
echo Done! Output: %~dp0dist\YAI Power.exe
pause
