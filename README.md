# FaceVault (Linux Edition)

Offline face-recognition photo & video organizer built for Linux with **OpenVINO** (Intel Arc A370M GPU / Intel CPU acceleration) and a native **PySide6 / Qt6** desktop interface.

## Architecture

- **Native Rust Backend (`backend-rs/`)**: High-performance compiled binary (`facevault-backend`, ~3.7 MB stripped with fat-LTO, ~5 ms cold startup) using Axum loopback HTTP (`127.0.0.1:0` with constant-time per-launch token authentication, POSIX `flock` single-instance guard, parent-PID watchdog), bundled SQLite WAL, native Rust image decoding & Umeyama face alignment + DBSCAN clustering, and ONNX Runtime (`ort` + OpenVINO / CPU execution providers for SCRFD `det_10g.onnx`, ArcFace `w600k_r50.onnx`, and `yolov8n.onnx`).
- **Desktop Frontend (`frontend/facevault_ui`)**: Native PySide6 / Qt6 application tailored for KDE Plasma / Linux desktops (10 views: Dashboard, Staging Area, Identity Manager, Folder Scanner, Scan Sources, Event Logs, Audit Logs, GPU Hardware & Benchmark, Data Analytics, Settings), `QtMultimedia` video playback, WebP/HEIC preview support, and FreeDesktop / Dolphin file reveal.
- **Legacy Python Reference Backend (`backend/facevault`)**: Retained as an optional fallback (`FACEVAULT_USE_PYTHON_BACKEND=1`).

## Quick Start

```bash
# 1. Provision the Python 3.11 virtual environment via uv
./scripts/setup_linux.sh

# 2. Launch FaceVault
./run.sh
```

### Optional: Enable Intel Arc A370M GPU Compute on Fedora

Out of the box, OpenVINO accelerates inference on your Intel CPU (`i7-12700H`) and automatically switches to **Intel Arc A370M (`GPU`)** as soon as the Intel compute runtime is installed:

```bash
sudo dnf install intel-compute-runtime level-zero
```

### Optional: Install KDE Plasma Application Launcher

```bash
./scripts/install_desktop_entry.sh
```

## Testing

```bash
# Backend + Frontend full test suite
./backend/scripts/run_tests.sh
```

## Release Packaging

```bash
# Default lightweight build: 3.7 MB Rust binary + system PySide6/Qt6 UI (~660 KB, no PyInstaller bloat)
./build.sh --clean
./dist/FaceVault/FaceVault

# Install locally to ~/.local/share/facevault + KDE Application Launcher
./scripts/install_linux.sh

# Optional: freeze Qt6/PySide6 with PyInstaller for systems without python3-pyside6
./build.sh --clean --bundle-qt
```
