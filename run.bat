@echo off
chcp 65001 >nul
rem Запуск ассистента без окна консоли (логи пишутся в logs\app.log)
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m app.main
) else (
    echo Не найдено виртуальное окружение .venv
    echo Запустите install.bat
    pause
)
