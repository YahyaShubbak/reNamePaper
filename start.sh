#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PYTHON="$SCRIPT_DIR/.venv/bin/python"

if [[ ! -x "$VENV_PYTHON" ]]; then
    echo "Virtuelle Umgebung \".venv\" wurde noch nicht erstellt."
    echo "Bitte zuerst \"./install.sh\" ausfuehren."
    exit 1
fi

exec "$VENV_PYTHON" -m renamepaper "$@"
