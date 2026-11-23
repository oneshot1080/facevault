#!/usr/bin/env bash
set -euo pipefail

# Install FaceVault locally for the current user (~/.local) using system Qt6/PySide6 + Rust binary.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${ROOT_DIR}/dist/FaceVault"
INSTALL_ROOT="${XDG_DATA_HOME:-${HOME}/.local/share}/facevault"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"

if [[ ! -x "${DIST_DIR}/FaceVault" || ! -x "${DIST_DIR}/backend/facevault-backend" ]]; then
    echo "Release package not found at ${DIST_DIR}. Running ./build.sh first..."
    "${ROOT_DIR}/build.sh" --clean
fi

mkdir -p "${INSTALL_ROOT}" "${BIN_DIR}" "${APPS_DIR}"
rm -rf "${INSTALL_ROOT:?}/backend" "${INSTALL_ROOT:?}/ui" "${INSTALL_ROOT:?}/desktop"
cp -a "${DIST_DIR}/." "${INSTALL_ROOT}/"
ln -sf "${INSTALL_ROOT}/FaceVault" "${BIN_DIR}/facevault"

sed "s|__FACEVAULT_EXEC__|${INSTALL_ROOT}/FaceVault|g" \
    "${ROOT_DIR}/packaging/facevault.desktop" > "${APPS_DIR}/facevault.desktop"
chmod +x "${APPS_DIR}/facevault.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
fi

echo "Installed FaceVault to ${INSTALL_ROOT} ($(du -sh "${INSTALL_ROOT}" | cut -f1))"
echo "CLI command:   ${BIN_DIR}/facevault"
echo "Desktop entry: ${APPS_DIR}/facevault.desktop"
