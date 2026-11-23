#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APPS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
TARGET="${APPS_DIR}/facevault.desktop"
EXEC_PATH="${ROOT_DIR}/run.sh"

if [[ -x "${ROOT_DIR}/dist/FaceVault/FaceVault" ]]; then
    EXEC_PATH="${ROOT_DIR}/dist/FaceVault/FaceVault"
fi

mkdir -p "${APPS_DIR}"
sed "s|__FACEVAULT_EXEC__|${EXEC_PATH}|g" "${ROOT_DIR}/packaging/facevault.desktop" > "${TARGET}"
chmod +x "${TARGET}"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
fi

echo "Installed desktop entry: ${TARGET} -> ${EXEC_PATH}"
