[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $PytestArgs
)

$ErrorActionPreference = 'Stop'
$backendRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = if ($env:FACEVAULT_PYTHON) { $env:FACEVAULT_PYTHON } else { 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' }
$baseTemp = if ($env:PYTEST_BASETEMP) { $env:PYTEST_BASETEMP } else { 'D:\tmp\pytest-facevault' }

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "gpu_env interpreter not found: $python. Set FACEVAULT_PYTHON to override."
}

$resolvedTemp = [IO.Path]::GetFullPath($baseTemp)
$repoRoot = (Resolve-Path (Join-Path $backendRoot '..')).Path.TrimEnd('\') + '\'
if ($resolvedTemp.TrimEnd('\') + '\' -like "$repoRoot*") {
    throw "PYTEST_BASETEMP must not be inside the repository: $resolvedTemp"
}
New-Item -ItemType Directory -Force -Path $resolvedTemp | Out-Null
$runTemp = Join-Path $resolvedTemp ("run-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $runTemp | Out-Null

$env:PYTHONPATH = $backendRoot
Push-Location $backendRoot
$exitCode = 1
try {
    & $python -m pytest tests --basetemp $runTemp @PytestArgs
    $exitCode = $LASTEXITCODE
}
finally {
    if (Test-Path -LiteralPath $runTemp) {
        Remove-Item -LiteralPath $runTemp -Recurse -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
exit $exitCode
