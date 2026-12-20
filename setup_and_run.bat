@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

title PostureGuard — One-Click Setup ^& Launcher

echo ========================================================
echo   PostureGuard — Edge-CV Desk Posture ^& Screen-Time
echo ========================================================
echo.

REM 1. Prefer Python 3.12 / 3.11 / 3.10 (MediaPipe 0.10.21 wheel compatibility)
set "PY_CMD="
where py >nul 2>nul
if %errorlevel%==0 (
    py -3.12 -c "import sys" >nul 2>nul && set "PY_CMD=py -3.12"
    if not defined PY_CMD py -3.11 -c "import sys" >nul 2>nul && set "PY_CMD=py -3.11"
    if not defined PY_CMD py -3.10 -c "import sys" >nul 2>nul && set "PY_CMD=py -3.10"
)
if not defined PY_CMD (
    where python >nul 2>nul && set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [ERROR] Python 3.10 - 3.12 was not found on PATH.
    echo Install Python 3.12 ^(64-bit^) from https://www.python.org/downloads/
    echo Make sure to check "Add python.exe to PATH".
    pause
    exit /b 1
)

echo [1/4] Using Python: %PY_CMD%

REM 2. Create virtual environment on first run
if not exist ".venv\Scripts\python.exe" (
    echo [2/4] Creating virtual environment ^(.venv^)...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [2/4] Virtual environment ready.
)

REM 3. Install dependencies once (delete .venv\.deps_installed to force reinstall)
if not exist ".venv\.deps_installed" (
    echo [3/4] Installing dependencies ^(first run only, ~1-2 min^)...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed. Verify Python 3.10-3.12 ^(64-bit^).
        pause
        exit /b 1
    )
    echo ok> ".venv\.deps_installed"
) else (
    echo [3/4] Dependencies already installed.
)

REM 4. Launch app and open dashboard automatically after startup
echo [4/4] Starting PostureGuard...
echo       Sit upright for 3 seconds to calibrate your baseline.
echo       Dashboard: http://localhost:5000/
echo       Mobile   : Look for the LAN URL printed below or on the dashboard.
echo.

start "" cmd /c "timeout /t 4 /nobreak >nul && start http://localhost:5000/"
".venv\Scripts\python.exe" main.py

if errorlevel 1 (
    echo.
    echo [ERROR] PostureGuard exited with an error.
    pause
)
