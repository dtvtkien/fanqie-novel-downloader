#!/usr/bin/env bash
# Fanqie Novel Downloader - Linux / macOS launcher
set -e
cd "$(dirname "$0")"

echo "============================================"
echo "  Fanqie Novel Downloader  v1.1.0"
echo "============================================"
echo

# ---------- 1. Find Python 3.9+ ----------
PYTHON_BIN=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            break
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    echo "[Error] Python 3.9 or later was not found. Please install it first."
    echo "       Download: https://www.python.org/downloads/"
    exit 1
fi

# ---------- 2. Create a virtual environment (fall back to system Python on failure) ----------
VENV_DIR=".venv"
VENV_PY="$VENV_DIR/bin/python"

if [ ! -x "$VENV_PY" ]; then
    echo "[1/3] First run, creating virtual environment .venv ..."
    if ! "$PYTHON_BIN" -m venv "$VENV_DIR" >/dev/null 2>&1; then
        echo "[Warning] Failed to create the virtual environment. Using system Python directly."
        echo "       On Debian/Ubuntu, run: sudo apt install python3-venv"
    fi
fi

PY_RUN="$VENV_PY"
if [ ! -x "$PY_RUN" ]; then
    PY_RUN="$PYTHON_BIN"
fi

if ! "$PY_RUN" -m pip --version >/dev/null 2>&1; then
    echo "[Note] This Python has no pip. Trying to repair it..."
    "$PY_RUN" -m ensurepip --upgrade >/dev/null 2>&1 || true
    if ! "$PY_RUN" -m pip --version >/dev/null 2>&1; then
        echo "[Warning] Could not repair pip. Using system Python directly."
        PY_RUN="$PYTHON_BIN"
    fi
fi

# ---------- 3. Install dependencies (Tsinghua mirror) ----------
MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"
echo "[2/3] Checking dependencies (the first install may take 1-2 minutes)..."
if ! "$PY_RUN" -m pip install --disable-pip-version-check -r requirements.txt -i "$MIRROR" -q; then
    echo "[Warning] Install from the Tsinghua mirror failed. Trying the official index..."
    if ! "$PY_RUN" -m pip install --disable-pip-version-check -r requirements.txt -q; then
        echo "[Error] Failed to install dependencies. Check your network and try again."
        exit 1
    fi
fi

# ---------- 4. Start the server (app.py opens the browser automatically) ----------
echo "[3/3] Starting the server..."
echo "The browser will open automatically. If not, visit: http://127.0.0.1:8000"
echo "Press Ctrl+C to stop the server."
echo

exec "$PY_RUN" app.py
