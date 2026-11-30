@echo off
setlocal
set "PLC_GIT=%~dp0.plc-tools\Git\cmd"
set "PLC_PYTHON=%~dp0.plc-tools\Python313\tools"
if not exist "%PLC_GIT%\git.exe" (
    echo PLC Git could not be found. Keep this file in the PLC folder.
    exit /b 1
)
if not exist "%PLC_PYTHON%\python.exe" (
    echo PLC Python could not be found. Keep this file in the PLC folder.
    exit /b 1
)
cd /d "%~dp0" || exit /b 1
set "PATH=%PLC_GIT%;%PLC_PYTHON%;%PLC_PYTHON%\Scripts;%PATH%"

rem Trust this workspace checkout for this shell because Codex cloned it under its own account.
if not defined GIT_CONFIG_COUNT set "GIT_CONFIG_COUNT=0"
set "GIT_CONFIG_KEY_%GIT_CONFIG_COUNT%=safe.directory"
set "GIT_CONFIG_VALUE_%GIT_CONFIG_COUNT%=%CD:\=/%"
set /a "GIT_CONFIG_COUNT+=1" >nul

"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile
exit /b %ERRORLEVEL%
