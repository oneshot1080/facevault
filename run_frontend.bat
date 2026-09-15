@echo off
if not defined FACEVAULT_PYTHON_PATH (
    if exist "%USERPROFILE%\miniconda3\envs\gpu_env\python.exe" (
        set "FACEVAULT_PYTHON_PATH=%USERPROFILE%\miniconda3\envs\gpu_env\python.exe"
    )
)
cd /d "%~dp0frontend\bin\x64\Release\net8.0-windows10.0.19041.0\win-x64"
start "" "FaceVault.exe"
