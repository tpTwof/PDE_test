param([int]$Port = 8060, [switch]$Setup)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:UV_PROJECT_ENVIRONMENT = '.venv-app'
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
$env:PYTHONUTF8 = '1'
if ($Setup) {
    uv sync --locked
    if ($LASTEXITCODE) { throw 'uv sync failed' }
    .\.venv-app\Scripts\python.exe -m backend.knowledge_base.ingestion
    if ($LASTEXITCODE) { throw 'DOCX import failed' }
    npm.cmd --prefix frontend ci --cache .npm-cache --no-audit --no-fund
    if ($LASTEXITCODE) { throw 'npm ci failed' }
    npm.cmd --prefix frontend run generate
    if ($LASTEXITCODE) { throw 'contract generation failed' }
    npm.cmd --prefix frontend run build
    if ($LASTEXITCODE) { throw 'frontend build failed' }
}
.\.venv-app\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port $Port
