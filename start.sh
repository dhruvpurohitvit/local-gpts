#!/bin/sh
# Sovereign AI - install (first time) and start.  Usage: ./start.sh [stop|status|setup]
cd "$(dirname "$0")" || exit 1
for candidate in python3.12 python3.11 python3.13 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    exec "$candidate" sovereign.py "$@"
  fi
done
echo "Python 3.10 or newer is needed."
echo "  macOS:  brew install python@3.12      Ubuntu:  sudo apt install python3 python3-venv"
exit 1
