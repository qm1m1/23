# Build the customer-facing Windows installer. The installer itself requests
# elevation for firewall and MQTT setup.
[CmdletBinding()]
param(
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Missing .venv\\Scripts\\python.exe. Prepare the build environment first."
}

$requiredModel = Join-Path $root "yolov8x.pt"
if (-not (Test-Path -LiteralPath $requiredModel)) {
    throw "Missing delivery model: $requiredModel. Place the verified YOLO weight before building."
}

& $python -m PyInstaller --version 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller..." -ForegroundColor Cyan
    & $python -m pip install "pyinstaller>=6.10,<7"
}

$dist = Join-Path $root "build\dist"
$work = Join-Path $root "build\work"
$env:UAV_PACKAGING = "1"
& $python -m PyInstaller --noconfirm --clean `
    --distpath $dist --workpath $work `
    (Join-Path $PSScriptRoot "uav_insight.spec")
$env:UAV_PACKAGING = $null
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

if ($SkipInstaller) {
    Write-Host "Application folder created: $dist\UAV Insight" -ForegroundColor Green
    exit 0
}

$iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if (-not $iscc) {
    throw "Inno Setup 6 (ISCC.exe) was not found. Install it and rerun, or use -SkipInstaller."
}
& $iscc.Source (Join-Path $PSScriptRoot "uav_insight.iss")
if ($LASTEXITCODE -ne 0) { throw "Installer build failed." }
Write-Host "Installer created: $root\build\release\UAV-Insight-Setup.exe" -ForegroundColor Green
