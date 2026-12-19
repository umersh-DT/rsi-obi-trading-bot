@echo off
title Binance RSI-14 Short Automator
cd /d "%~dp0"

echo ========================================================
echo   Binance Futures RSI(14) Short Automator - Local Setup
echo ========================================================
echo.

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [ERROR] Python is not installed or not added to PATH.
    echo.
    echo 1. Download Python 3.11 or 3.12 from: https://www.python.org/downloads/
    echo 2. IMPORTANT: Tick the checkbox "Add python.exe to PATH" during install.
    echo 3. Double-click start_windows.bat again.
    echo.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating isolated Python virtual environment...
    python -m venv .venv
)

echo [2/3] Checking and installing required packages...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\pip.exe" install -r requirements.txt -q

echo [3/3] Starting Trading Engine and opening Control Panel...
echo.
echo Keep this black window minimized while the bot is trading!
echo Press CTRL+C anytime to stop the bot.
echo.

start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 8000
pause
