#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "========================================================"
echo "  Binance Futures RSI(14) Short Automator - Local Setup"
echo "========================================================"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 is not installed."
  echo "Install Python 3.11+ from https://www.python.org/downloads/ (or via brew/apt) and re-run."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] Creating isolated Python virtual environment..."
  python3 -m venv .venv
fi

echo "[2/3] Installing required packages..."
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q

echo "[3/3] Starting Trading Engine and opening Control Panel..."
echo "Keep this terminal window running while the bot is active (Ctrl+C to stop)."

(
  sleep 2
  if command -v open >/dev/null 2>&1; then
    open "http://127.0.0.1:8000" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "http://127.0.0.1:8000" >/dev/null 2>&1 || true
  fi
) &

exec .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
