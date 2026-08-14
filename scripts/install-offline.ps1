param(
    [string]$Python = "py",
    [string]$WheelDirectory = "wheelhouse"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$wheelPath = Join-Path $projectRoot $WheelDirectory
if (-not (Test-Path -LiteralPath $wheelPath -PathType Container)) {
    throw "wheel directory does not exist: $wheelPath"
}

Push-Location $projectRoot
try {
    & $Python -m pip install --no-index --find-links $wheelPath exchange-mail-mcp==0.1.0
    if ($LASTEXITCODE -ne 0) { throw "offline installation failed" }
} finally {
    Pop-Location
}
