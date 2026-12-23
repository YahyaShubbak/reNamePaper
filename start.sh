#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PYTHON="$SCRIPT_DIR/.venv/bin/python"

if [[ ! -x "$VENV_PYTHON" ]]; then
    echo "Virtual environment \".venv\" has not been created yet."
    echo "Please run \"./install.sh\" first."
    exit 1
fi

# -P: Module nie aus dem aktuellen Ordner laden
exec "$VENV_PYTHON" -P -m renamepaper "$@"
