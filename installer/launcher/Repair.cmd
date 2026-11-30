@echo off
setlocal
set "APP_DIR=%~dp0.."
echo Repairing AI-Manager environment...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APP_DIR%\bootstrap.ps1" -Repair -InstallDir "%APP_DIR%"
if errorlevel 1 (
  echo Repair failed. Inspect "%LOCALAPPDATA%\AI-Manager\bootstrap.log".
  pause
  exit /b 1
)
echo Repair completed cleanly.
pause
exit /b 0
