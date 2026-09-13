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
$RequirementsFile = Join-Path $BackendDir "requirements.lock"

if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    throw "Set FACEVAULT_PYTHON_PATH or pass -PythonExe with the Python 3.10 release environment."
}
if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}

Write-Host "Cleaning up previous build directories..." -ForegroundColor Yellow
Remove-Item -Path (Join-Path $ProjectDir "bin") -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path (Join-Path $ProjectDir "obj") -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "Installing locked backend runtime..." -ForegroundColor Yellow
& $PythonExe -m pip install -r $RequirementsFile
if ($LASTEXITCODE -ne 0) { throw "Backend runtime install failed with exit code $LASTEXITCODE" }
& $PythonExe -m pip install PyInstaller==6.19.0
if ($LASTEXITCODE -ne 0) { throw "PyInstaller install failed with exit code $LASTEXITCODE" }

$PackageRoot = Join-Path ([IO.Path]::GetTempPath()) ("facevault-package-" + [guid]::NewGuid().ToString("N"))
$PyInstallerArgs = @(
    "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
    "--name", "facevault-backend", "--paths", $BackendDir,
    "--distpath", (Join-Path $PackageRoot "dist"),
    "--workpath", (Join-Path $PackageRoot "work"),
    "--specpath", (Join-Path $PackageRoot "spec"),
    "--collect-all", "insightface", "--collect-all", "onnxruntime",
    "--collect-all", "sqlite_vec", "--collect-all", "ultralytics",
    (Join-Path $BackendDir "facevault\main.py")
)

Write-Host "Packaging backend runtime..." -ForegroundColor Yellow
& $PythonExe @PyInstallerArgs
if ($LASTEXITCODE -ne 0) { throw "Backend packaging failed with exit code $LASTEXITCODE" }

Write-Host "Restoring packages..." -ForegroundColor Yellow
dotnet restore $ProjectFile

Write-Host "Compiling FaceVault Release binary (win-x64)..." -ForegroundColor Yellow
dotnet build $ProjectFile -c Release -r win-x64 -p:Platform=x64

if ($LASTEXITCODE -eq 0) {
    Write-Host "=============================================" -ForegroundColor Green
    Write-Host " FaceVault Frontend Build Succeeded!         " -ForegroundColor Green
    Write-Host "=============================================" -ForegroundColor Green
    $OutputDir = Join-Path $ProjectDir "bin\x64\Release\net8.0-windows10.0.19041.0\win-x64"
    $PackagedBackend = Join-Path $PackageRoot "dist\facevault-backend"
    $BackendOutput = Join-Path $OutputDir "backend"
    Copy-Item -LiteralPath $PackagedBackend -Destination $BackendOutput -Recurse -Force
    if (-not (Test-Path -LiteralPath (Join-Path $BackendOutput "facevault-backend.exe"))) {
        throw "Packaged backend executable was not copied to the release output."
    }
    Write-Host "Executables are located in: $OutputDir" -ForegroundColor Gray
} else {
    Write-Error "Build Failed with exit code $LASTEXITCODE"
}
