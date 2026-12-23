#!/bin/bash
set -e
cd -- "$(dirname -- "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
if ! .venv/bin/python -c "from importlib.metadata import version; from crossdesk import __version__; import customtkinter; from PIL import Image; import sys; sys.exit(version('crossdesk') != __version__)" >/dev/null 2>&1; then
    .venv/bin/python -m pip install -e .
fi
mkdir -p .crossdesk
nohup .venv/bin/python -m crossdesk --data-dir "$PWD/.crossdesk" > .crossdesk/launch.log 2>&1 < /dev/null &
printf 'CrossDesk started (PID %s). Use the menu bar icon to quit.\n' "$!"
