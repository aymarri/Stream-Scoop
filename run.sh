#!/usr/bin/env bash
# Stream Scoop launcher for macOS and Linux. Sets everything up the first time.
# Any arguments are passed on:  ./run.sh LINK --audio mp3
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python="$here/.venv/bin/python"

if [ ! -x "$python" ]; then
    for candidate in python3 python3.14 python3.13 python3.12 python3.11 python; do
        if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
            found="$candidate"
            break
        fi
    done
    if [ -z "${found:-}" ]; then
        echo "Stream Scoop needs Python 3.11 or newer: https://www.python.org/downloads/" >&2
        exit 1
    fi
    echo "First run, setting things up..."
    "$found" -m venv "$here/.venv"
fi

# Checks the packages themselves, so a failed install is simply retried next time.
if ! "$python" -c 'import sys, yt_dlp, rich, readchar, websockets
if sys.platform == "linux": import secretstorage' 2>/dev/null; then
    echo "Installing packages..."
    "$python" -m pip install --quiet --disable-pip-version-check -r "$here/requirements.txt"
fi

exec "$python" "$here/main.py" "$@"
