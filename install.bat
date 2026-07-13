@echo off
REM FaceVault Setup Script
REM Run this script to create the conda environment and install FaceVault.

echo ============================================
echo   FaceVault Setup for Intel Arc A370M
echo ============================================
echo.

REM Check conda
where conda >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] conda not found. Please install Miniconda first.
    echo Download: https://docs.conda.io/en/latest/miniconda.html
    pause
    exit /b 1
)

echo [1/4] Creating conda environment from conda_env.yml...
conda env create -f conda_env.yml
if %ERRORLEVEL% NEQ 0 (
    echo [WARN] Environment may already exist. Trying update...
    conda env update -f conda_env.yml --prune
)

echo.
echo [2/4] Activating environment...
call conda activate facevault

echo.
echo [3/4] Installing FaceVault in editable mode...
pip install -e .

echo.
echo [4/4] Pre-downloading InsightFace buffalo_l model (~300MB, first run only)...
python -c "from insightface.app import FaceAnalysis; app = FaceAnalysis(name='buffalo_l', root='%USERPROFILE%\.insightface', providers=['CPUExecutionProvider']); app.prepare(ctx_id=0, det_size=(640,640)); print('Model ready!')"

echo.
echo ============================================
echo   Setup complete!
echo ============================================
echo.
echo Usage:
echo   conda activate facevault
echo   facevault          -- launch TUI
echo   facevault tui      -- launch TUI (explicit)
echo   facevault service  -- run watcher in foreground
echo   facevault scan ^<path^>  -- quick scan from CLI
echo.
echo   facevault install-service  -- register Windows Service (admin required)
echo   facevault start-service    -- start service
echo   facevault stop-service     -- stop service
echo.
echo Log file: %USERPROFILE%\.facevault\facevault.log
echo Database: %USERPROFILE%\.facevault\facevault.db
echo.
pause
