Windows Installer
=================

Builds a per-user Windows installer using Inno Setup 6 (AIManager.iss) and bootstrap.ps1.

Needs Python 3.11+ (with pip and wheel) and Inno Setup 6 (ISCC.exe):
powershell -ExecutionPolicy Bypass -File .\installer\build.ps1

To bundle dependencies offline into installer\payload\:
powershell -ExecutionPolicy Bypass -File .\installer\build.ps1 -OfflineWheelhouse

Outputs to dist\AIManagerSetup.exe.
