@echo off
chcp 65001 >nul
setlocal EnableExtensions
title Fanqie Novel Downloader - Cleanup
cd /d "%~dp0"

echo ============================================
echo   Fanqie Novel Downloader - Cleanup
echo ============================================
echo.
echo The following runtime-generated content will be deleted (source files are not affected):
echo    [1] .venv / venv          virtual environment
echo    [2] __pycache__ / *.pyc   Python bytecode cache
echo    [3] downloads\*.txt       exported TXT files
echo    [4] .DS_Store / Thumbs.db system temp files
echo    [5] .fanqie_device.json   anonymous device / content key cache
echo.
set /p "CONFIRM=Type Y and press Enter to confirm (press Enter alone to cancel): "
if /i not "%CONFIRM%"=="Y" (
    echo.
    echo Cancelled. Nothing was changed.
    echo.
    pause
    exit /b 0
)

echo.
echo Cleaning up...

if not exist ".venv" if not exist "venv" echo [1/5] No virtual environment found, nothing to clean

if exist ".venv" (
    rmdir /s /q ".venv" 2>nul
    if exist ".venv" (
        echo [Warning] .venv could not be deleted; a program may be using it.
        echo        Close the running server window (run.bat^) first, then try again.
    ) else (
        echo [1/5] Deleted .venv
    )
)
if exist "venv" (
    rmdir /s /q "venv" 2>nul
    if exist "venv" (
        echo [Warning] venv could not be deleted. Close any program using it and try again.
    ) else (
        echo [1/5] Deleted venv
    )
)

for /d /r "%~dp0." %%d in (__pycache__) do @if exist "%%d" rd /s /q "%%d" 2>nul
echo [2/5] Cleaned __pycache__

for /r "%~dp0." %%f in (*.pyc) do @if exist "%%f" del /f /q "%%f" 2>nul
echo [2/5] Cleaned *.pyc

if exist "downloads" (
    for %%f in ("downloads\*.txt") do @if exist "%%~f" del /f /q "%%~f" 2>nul
    if exist "downloads\.vi-jobs" rmdir /s /q "downloads\.vi-jobs" 2>nul
    if exist "downloads\.tts" rmdir /s /q "downloads\.tts" 2>nul
)
echo [3/5] Removed TXT files and translation work files from the downloads directory

for /r "%~dp0." %%f in (.DS_Store Thumbs.db) do @if exist "%%f" del /f /q "%%f" 2>nul
echo [4/5] Cleaned system temp files

set "DEVICE_CLEANED="
if exist ".fanqie_device.json" (
    del /f /q ".fanqie_device.json" 2>nul
    set "DEVICE_CLEANED=1"
)
if exist ".fanqie_device.tmp" (
    del /f /q ".fanqie_device.tmp" 2>nul
    set "DEVICE_CLEANED=1"
)
if defined DEVICE_CLEANED (
    if exist ".fanqie_device.json" (
        echo [Warning] .fanqie_device.json could not be deleted. Delete it manually.
    ) else (
        echo [5/5] Deleted device key cache
    )
) else (
    echo [5/5] No device key cache found, nothing to clean
)

echo.
echo ============================================
echo  [Done] Runtime environment and exported files cleaned;
echo         the project is back to its initial state.
echo.
echo  For a full cleanup: close this window, then just delete
echo  the whole folder.
echo.
echo  This tool does not write to the registry, install system services,
echo  or modify the global Python, so deleting the folder
echo  leaves nothing behind on your system.
echo ============================================
echo.
pause
endlocal
