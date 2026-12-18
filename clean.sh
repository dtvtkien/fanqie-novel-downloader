#!/usr/bin/env bash
# Fanqie Novel Downloader - cleanup script
# Removes runtime-generated content and restores the project to its initial state; source files are not affected.
set -u
cd "$(dirname "$0")"

echo "============================================"
echo "  Fanqie Novel Downloader - Cleanup"
echo "============================================"
echo
echo "The following runtime-generated content will be deleted (source files are not affected):"
echo "   [1] .venv / venv          virtual environment"
echo "   [2] __pycache__ / *.pyc   Python bytecode cache"
echo "   [3] downloads/*.txt       exported TXT files"
echo "   [4] .DS_Store / Thumbs.db system temp files"
echo "   [5] .fanqie_device.json   anonymous device / content key cache"
echo

printf "Type Y and press Enter to confirm (press Enter alone to cancel): "
CONFIRM=""
read -r CONFIRM || true
if [ "$CONFIRM" != "Y" ] && [ "$CONFIRM" != "y" ]; then
    echo
    echo "Cancelled. Nothing was changed."
    exit 0
fi

echo
echo "Cleaning up..."

if [ ! -e ".venv" ] && [ ! -e "venv" ]; then
    echo "[1/5] No virtual environment found, nothing to clean"
fi

for dir in .venv venv; do
    if [ -e "$dir" ]; then
        if rm -rf "$dir" 2>/dev/null; then
            echo "[1/5] Deleted $dir"
        else
            echo "[Warning] $dir could not be deleted; a program may be using it."
            echo "       Close the running server window first, then try again."
        fi
    fi
done

find . -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null
echo "[2/5] Cleaned __pycache__"

find . -type f -name '*.pyc' -delete 2>/dev/null
echo "[2/5] Cleaned *.pyc"

if [ -d "downloads" ]; then
    find downloads -type f -name '*.txt' -delete 2>/dev/null
    rm -rf downloads/.vi-jobs downloads/.tts 2>/dev/null
fi
echo "[3/5] Removed TXT files and translation work files from the downloads directory"

find . -type f \( -name '.DS_Store' -o -name 'Thumbs.db' \) -delete 2>/dev/null
echo "[4/5] Cleaned system temp files"

device_cache_removed=0
for f in .fanqie_device.json .fanqie_device.tmp; do
    if [ -e "$f" ]; then
        rm -f "$f" 2>/dev/null && device_cache_removed=1
    fi
done
if [ "$device_cache_removed" -eq 1 ]; then
    echo "[5/5] Deleted device key cache"
else
    echo "[5/5] No device key cache found, nothing to clean"
fi

echo
echo "============================================"
echo "  [Done] Runtime environment and exported files cleaned;"
echo "         the project is back to its initial state."
echo
echo "  For a full cleanup: close this terminal, then just delete"
echo "  the whole folder."
echo
echo "  This tool does not write to the registry, install system services,"
echo "  or modify the global Python, so deleting the folder"
echo "  leaves nothing behind on your system."
echo "============================================"
