#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUST_BACKEND_DIR="${ROOT_DIR}/backend-rs"
FRONTEND_DIR="${ROOT_DIR}/frontend"
OUTPUT_DIR="${ROOT_DIR}/dist/FaceVault"
BACKEND_OUTPUT="${OUTPUT_DIR}/backend"
UI_OUTPUT="${OUTPUT_DIR}/ui"

export PATH="${HOME}/.cargo/bin:${PATH}"

PYTHON_EXE="${FACEVAULT_PYTHON_PATH:-}"
CLEAN=0
SKIP_BACKEND=0
SKIP_FRONTEND=0
BUNDLE_QT=0
KILL_RUNNING=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --python)
            PYTHON_EXE="$2"
            shift 2
            ;;
        --clean)
            CLEAN=1
            shift
            ;;
        --skip-backend)
            SKIP_BACKEND=1
            shift
            ;;
        --skip-frontend)
            SKIP_FRONTEND=1
            shift
            ;;
        --bundle-qt)
            BUNDLE_QT=1
            shift
            ;;
        --kill-running)
            KILL_RUNNING=1
            shift
            ;;
        -h|--help)
            echo "Usage: ./build.sh [--clean] [--skip-backend] [--skip-frontend] [--bundle-qt] [--python PATH] [--kill-running]"
            echo "  Default: packages lightweight system-PySide6 UI (~660 KB) + native Rust backend (3.7 MB)."
            echo "  --bundle-qt: also freeze PySide6/Qt6 with PyInstaller (+313 MB) for systems without python3-pyside6."
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

echo "============================================="
echo " Building FaceVault Linux Release Package    "
if [[ "$BUNDLE_QT" -eq 1 ]]; then
    echo " (Native Rust Backend + Frozen PySide6 Qt6)  "
else
    echo " (Native Rust Backend + System PySide6 Qt6)  "
fi
echo "============================================="

if pgrep -f "facevault-backend|facevault-desktop" >/dev/null 2>&1; then
    if [[ "$KILL_RUNNING" -eq 1 ]]; then
        echo "Stopping running FaceVault processes..."
        pkill -f "facevault-backend|facevault-desktop" || true
        sleep 0.5
    else
        echo "Cannot build while FaceVault is running. Close it or pass --kill-running." >&2
        exit 1
    fi
fi

if [[ "$CLEAN" -eq 1 ]]; then
    echo "Cleaning previous dist directory..."
    rm -rf "${OUTPUT_DIR}"
fi

mkdir -p "${OUTPUT_DIR}"

if [[ "$SKIP_BACKEND" -eq 0 ]]; then
    if ! command -v cargo >/dev/null 2>&1; then
        echo "Rust toolchain (cargo) not found. Install via https://rustup.rs" >&2
        exit 1
    fi

    echo "Building native Rust backend (release, LTO + stripped)..."
    (cd "${RUST_BACKEND_DIR}" && cargo build --release)

    RUST_BIN="${RUST_BACKEND_DIR}/target/release/facevault-backend"
    if [[ ! -x "$RUST_BIN" ]]; then
        echo "Compiled Rust backend missing at ${RUST_BIN}" >&2
        exit 1
    fi

    rm -rf "${BACKEND_OUTPUT}"
    mkdir -p "${BACKEND_OUTPUT}/lib"
    cp -f "${RUST_BIN}" "${BACKEND_OUTPUT}/facevault-backend"
    chmod +x "${BACKEND_OUTPUT}/facevault-backend"

    YOLO_MODEL="${RUST_BACKEND_DIR}/models/yolov8n.onnx"
    if [[ -f "$YOLO_MODEL" ]]; then
        cp -f "${YOLO_MODEL}" "${BACKEND_OUTPUT}/yolov8n.onnx"
    else
        echo "Warning: ${YOLO_MODEL} not found; body detection will be skipped." >&2
    fi

    # Bundle minimal ONNX Runtime + OpenVINO runtime shared libraries (deduplicated with symlinks)
    ORT_CAPI_DIR=""
    for cand in \
        "${ROOT_DIR}/.venv/lib/python3.11/site-packages/onnxruntime/capi" \
        "${ROOT_DIR}/.venv/lib/python3.12/site-packages/onnxruntime/capi" \
        "${HOME}/.facevault/venv/lib/python3.11/site-packages/onnxruntime/capi"; do
        if [[ -d "$cand" ]]; then
            ORT_CAPI_DIR="$cand"
            break
        fi
    done

    if [[ -n "$ORT_CAPI_DIR" ]]; then
        echo "Bundling minimal ONNX Runtime + OpenVINO shared libraries from ${ORT_CAPI_DIR}..."
        LIB_OUT="${BACKEND_OUTPUT}/lib"
        for lib in \
            libonnxruntime.so.1.24.1 \
            libonnxruntime_providers_shared.so \
            libonnxruntime_providers_openvino.so \
            libopenvino.so.2541 \
            libopenvino_onnx_frontend.so.2541 \
            libopenvino_intel_cpu_plugin.so \
            libopenvino_intel_gpu_plugin.so \
            libopenvino_auto_plugin.so \
            libopenvino_hetero_plugin.so \
            libtbb.so.12 \
            libtbbmalloc.so; do
            if [[ -f "${ORT_CAPI_DIR}/${lib}" ]]; then
                cp -f "${ORT_CAPI_DIR}/${lib}" "${LIB_OUT}/${lib}"
            fi
        done
        (
            cd "${LIB_OUT}"
            [[ -f libonnxruntime.so.1.24.1 ]] && ln -sf libonnxruntime.so.1.24.1 libonnxruntime.so.1 && ln -sf libonnxruntime.so.1.24.1 libonnxruntime.so
            [[ -f libopenvino.so.2541 ]] && ln -sf libopenvino.so.2541 libopenvino.so
            [[ -f libopenvino_onnx_frontend.so.2541 ]] && ln -sf libopenvino_onnx_frontend.so.2541 libopenvino_onnx_frontend.so
            [[ -f libtbb.so.12 ]] && ln -sf libtbb.so.12 libtbb.so
        )
    else
        echo "Warning: onnxruntime/capi not found; system libonnxruntime.so will be used at runtime." >&2
    fi

    echo "Rust backend binary size: $(du -h "${BACKEND_OUTPUT}/facevault-backend" | cut -f1)"
    echo "Total packaged backend size: $(du -sh "${BACKEND_OUTPUT}" | cut -f1)"
fi

if [[ "$SKIP_FRONTEND" -eq 0 ]]; then
    if [[ "$BUNDLE_QT" -eq 1 ]]; then
        if [[ -z "$PYTHON_EXE" || ! -x "$PYTHON_EXE" ]]; then
            for cand in \
                "${ROOT_DIR}/.venv/bin/python" \
                "${BACKEND_DIR}/.venv/bin/python" \
                "${HOME}/.facevault/venv/bin/python"; do
                if [[ -x "$cand" ]]; then
                    PYTHON_EXE="$cand"
                    break
                fi
            done
        fi
        if [[ -z "$PYTHON_EXE" || ! -x "$PYTHON_EXE" ]]; then
            echo "Python runtime with PyInstaller not found. Pass --python PATH." >&2
            exit 1
        fi
        PACKAGE_ROOT="$(mktemp -d /tmp/facevault-build-XXXXXX)"
        trap 'rm -rf "${PACKAGE_ROOT}"' EXIT
        echo "Packaging standalone PySide6 desktop frontend with PyInstaller (${PYTHON_EXE})..."
        "${PYTHON_EXE}" -m PyInstaller \
            --noconfirm --clean --onedir \
            --name "facevault-desktop" \
            --paths "${FRONTEND_DIR}" \
            --distpath "${PACKAGE_ROOT}/fe-dist" \
            --workpath "${PACKAGE_ROOT}/fe-work" \
            --specpath "${PACKAGE_ROOT}/fe-spec" \
            "--exclude-module" "torch" \
            "--exclude-module" "onnxruntime" \
            "--exclude-module" "openvino" \
            "--exclude-module" "insightface" \
            "--exclude-module" "cv2" \
            "--exclude-module" "scipy" \
            "--exclude-module" "sklearn" \
            "--exclude-module" "pytest" \
            "${FRONTEND_DIR}/facevault_ui/__main__.py"

        rm -rf "${OUTPUT_DIR}/desktop" "${UI_OUTPUT}"
        cp -a "${PACKAGE_ROOT}/fe-dist/facevault-desktop" "${OUTPUT_DIR}/desktop"
        cat > "${OUTPUT_DIR}/FaceVault" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export FACEVAULT_PACKAGED_BACKEND="${DIR}/backend/facevault-backend"
exec "${DIR}/desktop/facevault-desktop" "$@"
EOF
        chmod +x "${OUTPUT_DIR}/FaceVault"
    else
        echo "Packaging lightweight PySide6 UI (uses native system Qt6/PySide6, no PyInstaller bloat)..."
        rm -rf "${OUTPUT_DIR}/desktop" "${UI_OUTPUT}"
        mkdir -p "${UI_OUTPUT}"
        cp -a "${FRONTEND_DIR}/facevault_ui" "${UI_OUTPUT}/facevault_ui"
        find "${UI_OUTPUT}" -type d -name "__pycache__" -exec rm -rf {} +
        find "${UI_OUTPUT}" -type f -name "*.pyc" -delete

        cat > "${OUTPUT_DIR}/FaceVault" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export FACEVAULT_PACKAGED_BACKEND="${DIR}/backend/facevault-backend"
export PYTHONPATH="${DIR}/ui${PYTHONPATH:+:${PYTHONPATH}}"

PYTHON_BIN="${FACEVAULT_PYTHON_PATH:-}"
if [[ -z "$PYTHON_BIN" ]]; then
    for cand in /usr/bin/python3 "$(command -v python3 2>/dev/null || true)"; do
        if [[ -n "$cand" && -x "$cand" ]] && "$cand" -c "import PySide6" >/dev/null 2>&1; then
            PYTHON_BIN="$cand"
            break
        fi
    done
fi

if [[ -z "$PYTHON_BIN" ]]; then
    echo "FaceVault requires system PySide6." >&2
    echo "Install on Fedora: sudo dnf install python3-pyside6" >&2
    exit 1
fi

exec "$PYTHON_BIN" -m facevault_ui "$@"
EOF
        chmod +x "${OUTPUT_DIR}/FaceVault"
        echo "Lightweight UI size: $(du -sh "${UI_OUTPUT}" | cut -f1)"
    fi
fi

echo "============================================="
echo " FaceVault Linux Build Completed!            "
echo " Output: ${OUTPUT_DIR} ($(du -sh "${OUTPUT_DIR}" | cut -f1))"
echo " Launch: ${OUTPUT_DIR}/FaceVault             "
echo "============================================="
