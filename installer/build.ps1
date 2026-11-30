param(
    [switch]$OfflineWheelhouse
)

$ErrorActionPreference = "Stop"
$InstallerDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $InstallerDir
$PayloadDir = Join-Path $InstallerDir "payload"

$py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pyCmd) { throw "Python not found." }
    $py = $pyCmd.Source
}

if (-not (Test-Path (Join-Path $InstallerDir "ai_manager.ico"))) {
    throw "Missing installer\ai_manager.ico"
}

Write-Host "1. Building AI-Manager wheel payload..."
if (Test-Path $PayloadDir) {
    Remove-Item -Recurse -Force $PayloadDir
}
New-Item -ItemType Directory -Path $PayloadDir -Force | Out-Null

if ($OfflineWheelhouse) {
    & $py -m pip wheel $RepoRoot -w $PayloadDir
} else {
    & $py -m pip wheel $RepoRoot --no-deps -w $PayloadDir
}

Write-Host "2. Checking Inno Setup compiler (ISCC.exe)..."
$isccCandidates = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    $cmd = Get-Command iscc -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
}

if (-not $iscc) {
    Write-Warning "Inno Setup 6 (ISCC.exe) is not installed. Wheel payload is ready in $PayloadDir."
    Write-Host "Install Inno Setup 6 and re-run installer\build.ps1 to output dist\AIManagerSetup.exe."
    exit 2
}

Write-Host "3. Compiling AIManagerSetup.exe via $iscc..."
& $iscc (Join-Path $InstallerDir "AIManager.iss")
Write-Host "Built dist\AIManagerSetup.exe cleanly."
