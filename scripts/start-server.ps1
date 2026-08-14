$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$serverExecutable = Join-Path $projectRoot ".venv\Scripts\mail-mcp-server.exe"

if ($env:WEB_CONCURRENCY -and $env:WEB_CONCURRENCY -ne "1") {
    throw "Exchange Mail MCP V1 requires WEB_CONCURRENCY=1"
}
$env:WEB_CONCURRENCY = "1"

if (-not (Test-Path -LiteralPath $serverExecutable -PathType Leaf)) {
    throw "server executable not found; install the project first"
}

& $serverExecutable
exit $LASTEXITCODE
