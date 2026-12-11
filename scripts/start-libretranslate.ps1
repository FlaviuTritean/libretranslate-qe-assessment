param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 5000,
    [string]$LoadOnly = "en,es",
    [int]$CharLimit = 500
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DataRoot = Join-Path $RepoRoot ".lt_data"

New-Item -ItemType Directory -Force -Path (Join-Path $DataRoot "data") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $DataRoot "config") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $DataRoot "cache") | Out-Null

$env:XDG_DATA_HOME = Join-Path $DataRoot "data"
$env:XDG_CONFIG_HOME = Join-Path $DataRoot "config"
$env:XDG_CACHE_HOME = Join-Path $DataRoot "cache"

$LtExe = Join-Path $RepoRoot ".venv\Scripts\libretranslate.exe"
if (-not (Test-Path $LtExe)) {
    throw "LibreTranslate executable not found at $LtExe. Create .venv and run 'pip install -r requirements.txt' first."
}

Write-Host "Starting LibreTranslate at http://${BindHost}:${Port} (languages: $LoadOnly, char-limit: $CharLimit)..."
& $LtExe `
    --host $BindHost `
    --port $Port `
    --load-only $LoadOnly `
    --char-limit $CharLimit `
    --disable-web-ui
