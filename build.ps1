param(
    [string]$PythonExe = $env:FACEVAULT_PYTHON_PATH
)

$ErrorActionPreference = "Stop"

Write-Host "=============================================" -ForegroundColor Cyan
Write-Host " Building FaceVault Frontend (Release Mode)  " -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan

$ProjectDir = Join-Path $PSScriptRoot "frontend"
$ProjectFile = Join-Path $ProjectDir "FaceVault.csproj"
$BackendDir = Join-Path $PSScriptRoot "backend"

if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    throw "Set FACEVAULT_PYTHON_PATH or pass -PythonExe with the Python 3.10 release environment."
}
if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}

Write-Host "Cleaning up previous build directories..." -ForegroundColor Yellow
Remove-Item -Path (Join-Path $ProjectDir "bin") -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path (Join-Path $ProjectDir "obj") -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "Using the selected pre-provisioned backend runtime..." -ForegroundColor Yellow

$PackageRoot = Join-Path "C:\fv" ([guid]::NewGuid().ToString("N").Substring(0, 8))
$YoloModel = Join-Path $BackendDir "yolov8n.onnx"
$InsightFacePoseData = Join-Path (Split-Path $PythonExe -Parent) "Lib\site-packages\insightface\data\objects\meanshape_68.pkl"
if (-not (Test-Path -LiteralPath $YoloModel)) {
    throw "Exported YOLO model not found: $YoloModel"
}
if (-not (Test-Path -LiteralPath $InsightFacePoseData)) {
    throw "InsightFace pose data not found: $InsightFacePoseData"
}
$env:YOLO_AUTOINSTALL = "False"
$PyInstallerArgs = @(
    "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
    "--name", "facevault-backend", "--paths", $BackendDir,
    "--distpath", (Join-Path $PackageRoot "dist"),
    "--workpath", (Join-Path $PackageRoot "work"),
    "--specpath", (Join-Path $PackageRoot "spec"),
    "--collect-data", "insightface", "--collect-data", "onnxruntime",
    "--collect-all", "sqlite_vec", "--exclude-module", "torch", "--exclude-module", "tkinter", "--exclude-module", "_tkinter", "--exclude-module", "matplotlib", "--add-data", "$YoloModel;.", "--add-data", "$InsightFacePoseData;objects",
    (Join-Path $BackendDir "facevault\main.py")
)

Write-Host "Packaging backend runtime..." -ForegroundColor Yellow
& $PythonExe @PyInstallerArgs
if ($LASTEXITCODE -ne 0) { throw "Backend packaging failed with exit code $LASTEXITCODE" }

Write-Host "Restoring packages..." -ForegroundColor Yellow
dotnet restore $ProjectFile

Write-Host "Publishing self-contained FaceVault release (win-x64)..." -ForegroundColor Yellow
dotnet publish $ProjectFile -c Release -r win-x64 --self-contained true -p:Platform=x64

if ($LASTEXITCODE -eq 0) {
    Write-Host "=============================================" -ForegroundColor Green
    Write-Host " FaceVault Frontend Build Succeeded!         " -ForegroundColor Green
    Write-Host "=============================================" -ForegroundColor Green
    $OutputDir = Join-Path $ProjectDir "bin\x64\Release\net8.0-windows10.0.19041.0\win-x64\publish"
    $PackagedBackend = Join-Path $PackageRoot "dist\facevault-backend"
    $BackendOutput = Join-Path $OutputDir "backend"
    if (Test-Path -LiteralPath $BackendOutput) {
        Remove-Item -LiteralPath $BackendOutput -Recurse -Force
    }
    Copy-Item -LiteralPath $PackagedBackend -Destination $BackendOutput -Recurse -Force
    if (-not (Test-Path -LiteralPath (Join-Path $BackendOutput "facevault-backend.exe"))) {
        throw "Packaged backend executable was not copied to the release output."
    }
    $NonPublishDir = Join-Path $ProjectDir "bin\x64\Release\net8.0-windows10.0.19041.0\win-x64"
    if (Test-Path -LiteralPath $NonPublishDir) {
        $NonPublishBackend = Join-Path $NonPublishDir "backend"
        if (Test-Path -LiteralPath $NonPublishBackend) {
            Remove-Item -LiteralPath $NonPublishBackend -Recurse -Force -ErrorAction SilentlyContinue
        }
        Copy-Item -LiteralPath $PackagedBackend -Destination $NonPublishBackend -Recurse -Force -ErrorAction SilentlyContinue
    }
    Write-Host "Executables are located in: $OutputDir" -ForegroundColor Gray
} else {
    Write-Error "Build Failed with exit code $LASTEXITCODE"
}
