#!/usr/bin/env bash
# Start the India Tax Calculator locally (http://127.0.0.1:8765). Nothing is uploaded anywhere.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Creating virtual environment (first run only)..."
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
PORT="${TAXCALC_PORT:-8765}"
( sleep 1.5; open "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true ) &
exec .venv/bin/python -m app.server
