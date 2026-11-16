param([string]$Python = "python")
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm --onefile --windowed --name PLC_DataSaver --exclude-module tkinter plc_app.py
    if ($LASTEXITCODE -ne 0) { throw "EXE build failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}
