@echo off
chcp 65001 >nul
setlocal EnableExtensions
title Fanqie Novel Downloader
cd /d "%~dp0"

echo ============================================
echo   Fanqie Novel Downloader  v1.1.0
echo ============================================
echo.

REM ---------- 1. Check Python ----------
python -c "import sys" >nul 2>nul
if errorlevel 1 (
    echo [Error] Python was not found. Please install Python 3.9 or later.
    echo        Be sure to check "Add Python to PATH" during installation.
    echo        Download: https://www.python.org/downloads/
    echo.
    pause
    exit /b 1
)

REM ---------- 2. Create a virtual environment (fall back to system Python on failure) ----------
set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo [1/3] First run, creating virtual environment .venv ...
    python -m venv "%VENV_DIR%" >nul 2>nul
)

REM Prefer the virtual environment; fall back to system Python if venv is unavailable or has no pip
set "PY_RUN=%VENV_PY%"
if not exist "%PY_RUN%" (
    echo [Warning] Failed to create the virtual environment. Using system Python directly.
    set "PY_RUN=python"
) else (
    "%PY_RUN%" -m pip --version >nul 2>nul
    if errorlevel 1 (
        echo [Note] The virtual environment has no pip. Trying to repair it...
        "%PY_RUN%" -m ensurepip --upgrade >nul 2>nul
        "%PY_RUN%" -m pip --version >nul 2>nul
        if errorlevel 1 (
            echo [Warning] The virtual environment is unusable. Using system Python directly.
            set "PY_RUN=python"
        )
    )
)

REM ---------- 3. Install dependencies (Tsinghua mirror) ----------
set "PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple"
echo [2/3] Checking dependencies (the first install may take 1-2 minutes)...
"%PY_RUN%" -m pip install --disable-pip-version-check -r requirements.txt -i %PIP_MIRROR% -q
if errorlevel 1 (
    echo [Warning] Install from the Tsinghua mirror failed. Trying the official index...
    "%PY_RUN%" -m pip install --disable-pip-version-check -r requirements.txt -q
    if errorlevel 1 (
        echo [Error] Failed to install dependencies. Check your network and try again.
        pause
        exit /b 1
    )
)

REM ---------- 4. Start the server (app.py opens the browser automatically) ----------
echo [3/3] Starting the server...
echo The browser will open automatically. If not, visit: http://127.0.0.1:8000
echo Close this window or press Ctrl+C to stop the server.
echo.

"%PY_RUN%" app.py

echo.
echo Server stopped.
pause
endlocal
