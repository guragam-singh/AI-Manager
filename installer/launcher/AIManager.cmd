@echo off
setlocal
set "APP_DIR=%~dp0.."
cd /d "%APP_DIR%"

if not exist ".venv\Scripts\pythonw.exe" (
  call "%~dp0Repair.cmd"
  if errorlevel 1 exit /b 1
)

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m ai_manager desktop
) else (
  ".venv\Scripts\python.exe" -m ai_manager desktop
)
exit /b 0
