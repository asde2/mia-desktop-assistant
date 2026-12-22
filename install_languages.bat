@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    echo .venv not found. Run install.ps1 first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" tools\install_languages.py
pause
