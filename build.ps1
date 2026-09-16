[CmdletBinding()]
param(
    [string]$PythonExe = $env:FACEVAULT_PYTHON_PATH,
    [switch]$Clean,
    [switch]$SkipBackend,
    [switch]$SkipFrontend,
    [switch]$KillRunning,
    [switch]$NoJunction
)

$ErrorActionPreference = "Stop"

Write-Host "=============================================" -ForegroundColor Cyan
Write-Host " Building FaceVault Release Package          " -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan

$Stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
$ProjectDir = Join-Path $PSScriptRoot "frontend"
$ProjectFile = Join-Path $ProjectDir "FaceVault.csproj"
$BackendDir = Join-Path $PSScriptRoot "backend"

# 1. Guard against locked files from running instances
$RunningProcs = Get-Process -Name "FaceVault", "facevault-backend" -ErrorAction SilentlyContinue
if ($RunningProcs) {
    if ($KillRunning) {
        Write-Host "Closing running FaceVault processes as requested by -KillRunning..." -ForegroundColor Yellow
        $RunningProcs | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 800
    } else {
        $names = ($RunningProcs | Select-Object -ExpandProperty ProcessName -Unique) -join ", "
        $pids = ($RunningProcs.Id) -join ", "
        throw "Cannot build while FaceVault is running ($names, PID: $pids). Please close the app or run .\build.ps1 -KillRunning"
    }
}

# 2. Auto-detect Python environment if not specified
if ([string]::IsNullOrWhiteSpace($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe)) {
    $Candidates = @(
        $env:FACEVAULT_PYTHON_PATH,
        (Join-Path $env:USERPROFILE "miniconda3\envs\gpu_env\python.exe"),
        (Join-Path $env:USERPROFILE "anaconda3\envs\gpu_env\python.exe"),
        (Join-Path $env:USERPROFILE ".facevault\gpu_env\Scripts\python.exe"),
        (Join-Path $PSScriptRoot "backend\.venv\Scripts\python.exe"),
        (Join-Path $PSScriptRoot ".venv\Scripts\python.exe")
    )
    foreach ($cand in $Candidates) {
        if (-not [string]::IsNullOrWhiteSpace($cand) -and (Test-Path -LiteralPath $cand)) {
            $PythonExe = $cand
            break
        }
    }
    if ([string]::IsNullOrWhiteSpace($PythonExe) -or -not (Test-Path -LiteralPath $PythonExe)) {
        $found = Get-Command "python.exe" -ErrorAction SilentlyContinue
        if ($found) { $PythonExe = $found.Source }
    }
}

if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    throw "Set FACEVAULT_PYTHON_PATH or pass -PythonExe with the Python 3.10 release environment."
}
if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}
Write-Host "Using Python environment: $PythonExe" -ForegroundColor Gray

# 3. Optional clean step (preserves incremental cache by default)
if ($Clean) {
    Write-Host "Cleaning up previous build directories..." -ForegroundColor Yellow
    Remove-Item -Path (Join-Path $ProjectDir "bin") -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -Path (Join-Path $ProjectDir "obj") -Recurse -Force -ErrorAction SilentlyContinue
}

$OutputDir = Join-Path $ProjectDir "bin\x64\Release\net8.0-windows10.0.19041.0\win-x64\publish"
$BackendOutput = Join-Path $OutputDir "backend"
$NonPublishDir = Join-Path $ProjectDir "bin\x64\Release\net8.0-windows10.0.19041.0\win-x64"
$NonPublishBackend = Join-Path $NonPublishDir "backend"

$PackageRoot = $null

try {
    # 4. Package backend runtime with PyInstaller (if not skipped)
    if (-not $SkipBackend) {
        Write-Host "Using the selected pre-provisioned backend runtime..." -ForegroundColor Yellow

        $PackageRoot = Join-Path "C:\fv" ([guid]::NewGuid().ToString("N").Substring(0, 8))
        $YoloModel = Join-Path $BackendDir "yolov8n.onnx"
        $InsightFacePoseData = Join-Path (Split-Path $PythonExe -Parent) "Lib\site-packages\insightface\data\objects\meanshape_68.pkl"

        if (-not (Test-Path -LiteralPath $YoloModel)) {
            throw "Exported YOLO model not found: $YoloModel"
        }

        # Dynamic fallback for non-Conda virtual environments (venv, pyenv, etc.)
        if (-not (Test-Path -LiteralPath $InsightFacePoseData)) {
            $resolvedPose = (& $PythonExe -c "import insightface, os; p = os.path.join(os.path.dirname(insightface.__file__), 'data', 'objects', 'meanshape_68.pkl'); print(p if os.path.exists(p) else '')" 2>$null)
            if ($resolvedPose) { $resolvedPose = $resolvedPose.Trim() }
            if ($resolvedPose -and (Test-Path -LiteralPath $resolvedPose)) {
                $InsightFacePoseData = $resolvedPose
            }
        }
        if (-not (Test-Path -LiteralPath $InsightFacePoseData)) {
            throw "InsightFace pose data not found: $InsightFacePoseData"
        }

        $CondaLibraryBin = Join-Path (Split-Path $PythonExe -Parent) "Library\bin"
        if (Test-Path -LiteralPath $CondaLibraryBin) {
            $env:PATH = "$CondaLibraryBin;" + $env:PATH
        }

        $env:YOLO_AUTOINSTALL = "False"
        $PyInstallerArgs = @(
            "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
            "--name", "facevault-backend", "--paths", $BackendDir,
            "--paths", $CondaLibraryBin,
            "--distpath", (Join-Path $PackageRoot "dist"),
            "--workpath", (Join-Path $PackageRoot "work"),
            "--specpath", (Join-Path $PackageRoot "spec"),
            "--collect-data", "insightface", "--collect-data", "onnxruntime",
            "--collect-all", "sqlite_vec",
            "--exclude-module", "torch",
            "--exclude-module", "torchvision",
            "--exclude-module", "torchaudio",
            "--exclude-module", "tkinter",
            "--exclude-module", "_tkinter",
            "--exclude-module", "matplotlib",
            "--exclude-module", "jax",
            "--exclude-module", "jaxlib",
            "--exclude-module", "llvmlite",
            "--exclude-module", "numba",
            "--exclude-module", "pyarrow",
            "--exclude-module", "pandas",
            "--exclude-module", "Cython",
            "--exclude-module", "IPython",
            "--exclude-module", "jupyter",
            "--exclude-module", "pytest",
            "--exclude-module", "unittest",
            "--exclude-module", "scipy",
            "--exclude-module", "sklearn",
            "--exclude-module", "skimage",
            "--exclude-module", "onnx",
            "--add-data", "$YoloModel;.",
            "--add-data", "$InsightFacePoseData;objects",
            (Join-Path $BackendDir "facevault\main.py")
        )

        Write-Host "Packaging backend runtime with PyInstaller (optimizing dependencies)..." -ForegroundColor Yellow
        & $PythonExe @PyInstallerArgs
        if ($LASTEXITCODE -ne 0) { throw "Backend packaging failed with exit code $LASTEXITCODE" }

        # Deploy packaged backend to publish output directory
        if (-not (Test-Path -LiteralPath $OutputDir)) {
            New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
        }
        $PackagedBackend = Join-Path $PackageRoot "dist\facevault-backend"
        if (Test-Path -LiteralPath $BackendOutput) {
            Remove-Item -LiteralPath $BackendOutput -Recurse -Force -ErrorAction SilentlyContinue
        }
        Copy-Item -LiteralPath $PackagedBackend -Destination $BackendOutput -Recurse -Force
        if (-not (Test-Path -LiteralPath (Join-Path $BackendOutput "facevault-backend.exe"))) {
            throw "Packaged backend executable was not copied to the release output."
        }
    }

    # 5. Build and publish Frontend (if not skipped)
    if (-not $SkipFrontend) {
        Write-Host "Publishing self-contained FaceVault release (win-x64)..." -ForegroundColor Yellow
        dotnet publish $ProjectFile -c Release -r win-x64 --self-contained true -p:Platform=x64
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed with exit code $LASTEXITCODE" }
    }

    # 6. Link or copy backend to non-publish folder (avoiding 860MB disk duplication)
    if (Test-Path -LiteralPath $NonPublishDir) {
        if (Test-Path -LiteralPath $NonPublishBackend) {
            Remove-Item -LiteralPath $NonPublishBackend -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $BackendOutput) {
            if (-not $NoJunction) {
                try {
                    New-Item -ItemType Junction -Path $NonPublishBackend -Target $BackendOutput -Force -ErrorAction Stop | Out-Null
                    Write-Host "Linked win-x64\backend -> publish\backend via NTFS Junction (Saved ~860 MB disk space)." -ForegroundColor Green
                } catch {
                    Write-Warning "Junction creation failed ($($_.Exception.Message)). Falling back to direct copy."
                    Copy-Item -LiteralPath $BackendOutput -Destination $NonPublishBackend -Recurse -Force -ErrorAction SilentlyContinue
                }
            } else {
                Copy-Item -LiteralPath $BackendOutput -Destination $NonPublishBackend -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }

    $Stopwatch.Stop()
    Write-Host "=============================================" -ForegroundColor Green
    Write-Host (" FaceVault Build Completed in {0:N1}s!         " -f $Stopwatch.Elapsed.TotalSeconds) -ForegroundColor Green
    Write-Host "=============================================" -ForegroundColor Green
    Write-Host "Release output: $OutputDir" -ForegroundColor Gray
    Write-Host "Executable:     $((Join-Path $OutputDir 'FaceVault.exe'))" -ForegroundColor Gray
} finally {
    # 7. Guaranteed temp directory cleanup (prevents multi-GB disk leaks in C:\fv)
    if ($PackageRoot -and (Test-Path -LiteralPath $PackageRoot)) {
        Write-Host "Cleaning up packaging temp directory: $PackageRoot" -ForegroundColor Gray
        Remove-Item -LiteralPath $PackageRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
    # Clean any stale orphaned folders in C:\fv older than 2 hours
    if (Test-Path "C:\fv") {
        Get-ChildItem -Path "C:\fv" -Directory -ErrorAction SilentlyContinue | Where-Object {
            $_.CreationTime -lt (Get-Date).AddHours(-2)
        } | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
}
