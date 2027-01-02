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

Write-Host "Starting CIRCUIT MCP Gateway on http://127.0.0.1:8050/mcp" -ForegroundColor Cyan
Write-Host "Tailscale Funnel URL: https://tech-kart.taild9bffe.ts.net/mcp" -ForegroundColor Green
Write-Host "Skill Index: $env:ECB_SKILL_ROUTER_INDEX_PATH" -ForegroundColor Yellow

Set-Location D:\Projects\circuit
& "D:\mcp-connector\.venv\Scripts\python.exe" -m apps.api.main
