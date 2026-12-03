param(
    [switch]$SkipArchive
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$spec = Join-Path $PSScriptRoot "AIPhotoManager.spec"
$releaseRoot = Join-Path $projectRoot "release"
$distRoot = Join-Path $releaseRoot "windows"
$workRoot = Join-Path $projectRoot "build\release"
$appRoot = Join-Path $distRoot "AIPhotoManager"
$archive = Join-Path $releaseRoot "AIPhotoManager-Final-Stable-Windows-x64.zip"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Project virtual environment not found: $python"
}

Set-Location -LiteralPath $projectRoot
& $python -m PyInstaller --noconfirm --clean `
    --distpath $distRoot --workpath $workRoot $spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

foreach ($relativePath in @(
    "photos",
    "cache",
    "backups",
    "outputs\video_frames",
    "outputs\upscaled"
)) {
    New-Item -ItemType Directory -Force `
        -Path (Join-Path $appRoot $relativePath) | Out-Null
}

if (-not $SkipArchive) {
    if (Test-Path -LiteralPath $archive) {
        Remove-Item -LiteralPath $archive -Force
    }
    Push-Location -LiteralPath $distRoot
    try {
        & tar.exe -a -cf $archive "AIPhotoManager"
        if ($LASTEXITCODE -ne 0) {
            throw "Archive creation failed with exit code $LASTEXITCODE"
        }
    }
    finally {
        Pop-Location
    }

    $hash = Get-FileHash -LiteralPath $archive -Algorithm SHA256
    $sizeGb = (Get-Item -LiteralPath $archive).Length / 1GB
    Write-Host ("Release: {0}" -f $archive)
    Write-Host ("Size: {0:N2} GB" -f $sizeGb)
    Write-Host ("SHA256: {0}" -f $hash.Hash)
}
