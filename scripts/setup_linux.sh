#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${ROOT_DIR}/.venv"

if ! command -v uv >/dev/null 2>&1; then
    echo "uv is required. Install it from https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

echo "Creating Python 3.11 virtual environment at ${VENV_DIR}..."
uv venv --python 3.11 "${VENV_DIR}"

echo "Installing FaceVault backend + PySide6 desktop dependencies..."
uv pip install --python "${VENV_DIR}/bin/python" \
    -e "${ROOT_DIR}/backend[desktop,dev]"

# insightface pulls vanilla onnxruntime which collides with onnxruntime-openvino
# in site-packages/onnxruntime/. Ensure onnxruntime-openvino owns the namespace.
uv pip uninstall --python "${VENV_DIR}/bin/python" onnxruntime >/dev/null 2>&1 || true
uv pip install --python "${VENV_DIR}/bin/python" --reinstall --no-deps onnxruntime-openvino==1.24.1

echo ""
echo "Verifying OpenVINO & PySide6 runtime..."
"${VENV_DIR}/bin/python" -c "
import onnxruntime as ort, openvino as ov
from PySide6 import QtWidgets, QtMultimedia
core = ov.Core()
print('  ONNX Runtime:', ort.__version__, ort.get_available_providers())
print('  OpenVINO:    ', ov.__version__, core.available_devices)
print('  PySide6:     OK')
"
echo ""
echo "Setup complete! Launch FaceVault with: ./run.sh"
echo "Tip (Intel Arc A370M GPU on Fedora): sudo dnf install intel-compute-runtime level-zero"
