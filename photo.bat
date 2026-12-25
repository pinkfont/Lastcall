@echo off
rem Choose the phone widget's background photo. Steps: docs\GIST.md
cd /d "%~dp0app"
if not exist .venv\Scripts\python.exe (
    echo Run setup.bat first.
    pause
    exit /b 1
)
.venv\Scripts\python.exe -m duetracker photo
echo.
pause
