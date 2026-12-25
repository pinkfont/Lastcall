@echo off
rem Set up the Google Calendar mirror. Steps: docs\GOOGLE_CALENDAR.md
cd /d "%~dp0app"
if not exist .venv\Scripts\python.exe (
    echo Run setup.bat first.
    pause
    exit /b 1
)
.venv\Scripts\python.exe -m duetracker calendar
echo.
pause
