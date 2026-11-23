#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Prefer system Python (native KDE Plasma Qt6/PySide6 integration) when available
# and the Rust backend binary is built; fall back to repo .venv otherwise.
PYTHON_EXE="${FACEVAULT_PYTHON_PATH:-}"

if [[ -z "$PYTHON_EXE" ]]; then
    if [[ -x "/usr/bin/python3" ]] && /usr/bin/python3 -c "import PySide6" >/dev/null 2>&1; then
        PYTHON_EXE="/usr/bin/python3"
    elif [[ -x "${ROOT_DIR}/.venv/bin/python" ]]; then
        PYTHON_EXE="${ROOT_DIR}/.venv/bin/python"
    fi
fi

if [[ -z "$PYTHON_EXE" || ! -x "$PYTHON_EXE" ]]; then
    echo "No suitable Python + PySide6 runtime found." >&2
    echo "Install system package: sudo dnf install python3-pyside6" >&2
    echo "Or run ./scripts/setup_linux.sh to create .venv." >&2
    exit 1
fi

export PYTHONPATH="${ROOT_DIR}/frontend:${ROOT_DIR}/backend${PYTHONPATH:+:${PYTHONPATH}}"
export FACEVAULT_PYTHON_PATH="${PYTHON_EXE}"
exec "${PYTHON_EXE}" -m facevault_ui "$@"
