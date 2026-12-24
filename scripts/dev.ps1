param([switch]$Cloud)

$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $options = @('run', '--locked')
    if ($Cloud) { $options += @('--extra', 'cloud') }
    uv @options fastapi dev
    if ($LASTEXITCODE -ne 0) { throw "FastAPI exited with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
