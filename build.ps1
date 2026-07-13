# build.ps1
# PowerShell script to build the FaceVault frontend in Release mode.

Write-Host "=============================================" -ForegroundColor Cyan
Write-Host " Building FaceVault Frontend (Release Mode)  " -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan

$ProjectDir = Join-Path $PSScriptRoot "frontend"
$ProjectFile = Join-Path $ProjectDir "FaceVault.csproj"

Write-Host "Cleaning up previous build directories..." -ForegroundColor Yellow
Remove-Item -Path (Join-Path $ProjectDir "bin") -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path (Join-Path $ProjectDir "obj") -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "Restoring packages..." -ForegroundColor Yellow
dotnet restore $ProjectFile

Write-Host "Compiling FaceVault Release binary (win-x64)..." -ForegroundColor Yellow
dotnet build $ProjectFile -c Release -r win-x64 -p:Platform=x64

if ($LASTEXITCODE -eq 0) {
    Write-Host "=============================================" -ForegroundColor Green
    Write-Host " FaceVault Frontend Build Succeeded!         " -ForegroundColor Green
    Write-Host "=============================================" -ForegroundColor Green
    $OutputDir = Join-Path $ProjectDir "bin\x64\Release\net8.0-windows10.0.19041.0\win-x64"
    Write-Host "Executables are located in: $OutputDir" -ForegroundColor Gray
} else {
    Write-Error "Build Failed with exit code $LASTEXITCODE"
}
