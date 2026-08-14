param(
    [string]$Python = "py",
    [string]$Destination = "wheelhouse",
    [switch]$IncludeDev
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$wheelPath = Join-Path $projectRoot $Destination
New-Item -ItemType Directory -Force -Path $wheelPath | Out-Null

Push-Location $projectRoot
try {
    $lockFile = if ($IncludeDev) {
        "requirements-win-py313-dev.lock"
    } else {
        "requirements-win-py313.lock"
    }
    & $Python -m pip download --dest $wheelPath -r $lockFile
    if ($LASTEXITCODE -ne 0) { throw "wheel download failed" }
    & $Python -m pip wheel --no-deps --wheel-dir $wheelPath .
    if ($LASTEXITCODE -ne 0) { throw "project wheel build failed" }
} finally {
    Pop-Location
}
