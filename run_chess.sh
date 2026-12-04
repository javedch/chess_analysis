#!/usr/bin/env bash
set -euo pipefail

# Move to the script's directory so relative paths (data/, output/, DuckDB) work anywhere
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Activate the virtual environment (adjust path if yours is named .venv or elsewhere)
VENV_DIR="$SCRIPT_DIR/.venv"
if [ ! -f "$VENV_DIR/bin/activate" ]; then
    echo "Error: Virtual environment not found at $VENV_DIR" >&2
    exit 1
fi

# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"

# Forward any arguments (e.g. --no-download, --month 2026-04) straight to run.py
exec python run.py "$@"