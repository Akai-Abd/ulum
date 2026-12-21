#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"

# Launch GUI unprivileged as the desktop user (privileged actions elevate narrowly)
exec "$DIR/.venv/bin/python" -c "from ulum.gui.window import run_gui; run_gui()" "$@"
