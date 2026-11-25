#!/usr/bin/env sh
# One-click start for macOS and Linux: makes a private Python environment in .venv the first time, installs the
# requirements (again only when requirements.txt changes), then runs the tracker at http://127.0.0.1:8501.
# Press Ctrl+C to stop it.
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Creating the Python environment in .venv ..."
  python3 -m venv .venv
fi
if ! cmp -s requirements.txt .venv/installed.txt; then
  echo "Installing the requirements ..."
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
  cp requirements.txt .venv/installed.txt
fi
echo "Starting the stock tracker at http://127.0.0.1:8501 (the first price download takes a minute) ..."
exec .venv/bin/python server.py
