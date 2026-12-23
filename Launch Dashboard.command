#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"
PORT="${PORT:-5050}"
URL="http://127.0.0.1:${PORT}"

# Ensure local Flask virtualenv exists
if [ ! -x "web/backend/.venv/bin/python" ]; then
  echo "Setting up Python virtual environment for Flask backend..."
  python3 -m venv web/backend/.venv
  web/backend/.venv/bin/pip install --quiet -r web/backend/requirements.txt
fi

# Ensure React frontend is built
if [ ! -f "web/frontend/dist/index.html" ]; then
  echo "Building React frontend..."
  (cd web/frontend && npm install && npm run build)
fi

# If server is already listening on PORT, just open the browser
if lsof -iTCP:"$PORT" -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "Lifecycle AI Monitor is already running at $URL — opening browser..."
  open "$URL"
  exit 0
fi

echo "Starting Lifecycle AI Monitor at $URL ..."
echo "Keep this window open while using the dashboard. Press Ctrl+C to stop."

(sleep 1.2 && open "$URL") &
exec env PORT="$PORT" web/backend/.venv/bin/python web/backend/app.py
