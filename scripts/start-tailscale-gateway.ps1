# Launch CIRCUIT HTTP API + Streamable HTTP MCP on port 8050 (matches active Tailscale Funnel)
# Public Tailscale Funnel URL: https://tech-kart.taild9bffe.ts.net/mcp
# Usage: powershell -ExecutionPolicy Bypass -File D:\Projects\circuit\scripts\start-tailscale-gateway.ps1

$ErrorActionPreference = "Stop"

$env:PYTHONPATH = "D:\Projects\circuit"
$env:ECB_API_HOST = "127.0.0.1"
$env:ECB_API_PORT = "8050"
$env:ECB_ALLOWED_HOSTS = "127.0.0.1,localhost,tech-kart.taild9bffe.ts.net,100.99.67.66"
$env:ECB_PUBLIC_MCP_BASE_URL = "https://tech-kart.taild9bffe.ts.net"
$env:ECB_MCP_PATH = "/mcp"
$env:ECB_MCP_STATELESS_HTTP = "true"

# Skill Router × SurrealDB + portable index fallback (zero lock contention with Antigravity)
$env:ECB_SKILL_ROUTER_ENABLED = "true"
$env:ECB_SKILL_ROUTER_BIN = "D:/Projects/skills/target/debug/skill-router.exe"
$env:ECB_SKILL_ROUTER_ROOT_DIR = "D:/Projects/skills"
$env:ECB_SKILL_ROUTER_INDEX_PATH = "D:/Projects/skills/registry/skill-index.json"
$env:ECB_SKILL_ROUTER_ARCHIVE_DIR = "D:/Packages/skill-archive/gemini-config-skills"

# Check CIRCUIT's local SurrealDB on port 8010
$surrealListening = Get-NetTCPConnection -LocalPort 8010 -State Listen -ErrorAction SilentlyContinue
if (-not $surrealListening) {
  $dockerRunning = $false
  try {
    docker info *> $null
    if ($LASTEXITCODE -eq 0) { $dockerRunning = $true }
  } catch {}
  if (-not $dockerRunning) {
    Write-Host "ERROR: CIRCUIT's local SurrealDB (ws://127.0.0.1:8010/rpc) is not running and Docker Desktop is stopped." -ForegroundColor Red
    Write-Host "Please start Docker Desktop first, then re-run this script." -ForegroundColor Yellow
    exit 1
  }
  Write-Host "Starting CIRCUIT local SurrealDB container (ecb-surreal-local) via auto-start..." -ForegroundColor Yellow
  $env:ECB_SURREALDB_AUTO_START = "true"
}

Write-Host "Starting CIRCUIT MCP Gateway on http://127.0.0.1:8050/mcp" -ForegroundColor Cyan
Write-Host "Tailscale Funnel URL: https://tech-kart.taild9bffe.ts.net/mcp" -ForegroundColor Green
Write-Host "Skill Index: $env:ECB_SKILL_ROUTER_INDEX_PATH" -ForegroundColor Yellow

Set-Location D:\Projects\circuit
& "D:\mcp-connector\.venv\Scripts\python.exe" -m apps.api.main
