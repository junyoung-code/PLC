param([string]$Python = "python")
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm plc_data.spec
    if ($LASTEXITCODE -ne 0) { throw "TXT-only EXE build failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}
