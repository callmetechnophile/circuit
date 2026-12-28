# CIRCUIT — Complete Installation Guide (Any Device, Any AI Agent)

> **CIRCUIT** (*Connect web AI agents to local IDEs — over MCP.*)  
> Repository: https://github.com/callmetechnophile/circuit · PyPI: https://pypi.org/project/cxrcxxt-mcp/ · Version: `v1.1.0` (`75` MCP tools)

This guide walks you from a **brand-new machine** (Windows, Linux, or macOS) to a working **local + remote CIRCUIT MCP deployment** connected to **any compatible AI agent**.

---

## Architecture & Security Boundary

```text
Web AI Agents (ChatGPT / Claude / Gemini / Generic Remote MCP)
   │  OpenAI Secure MCP Tunnel  OR  HTTPS (Tailscale Funnel / Cloudflare Named Tunnel)
   ▼
OAuth 2.1 /mcp-Only Gateway (apps/api/oauth_gateway.py, 127.0.0.1:8050)
   │  Public: /health, /.well-known/*, /oauth/*, /mcp
   │  Blocked publicly (404): /api/v1/*, /docs, /connections
   ▼
CIRCUIT API & Shared MCP Core (apps/api/main.py, 127.0.0.1:8000 — 75 tools)
   ├── Local IDEs (STDIO): Antigravity, Claude Code, Cursor, VS Code
   ├── SurrealDB 2.x (loopback only, 127.0.0.1:8010 — durable persistent storage)
   ├── Redis 7.x (optional, loopback only, 127.0.0.1:6379 — hot context window & leases)
   └── GitHub CLI `gh` (optional, read-only allowlisted, shell=False, repo-locked)
```

- **Never** expose SurrealDB (`8010`), Redis (`6379`), or the internal API (`8000`) directly to the internet.
- **Never** commit `.env`, `.ecb/*`, API keys, OAuth tokens, or backup keys to Git.

---

## Prerequisites

| Requirement | Notes |
|---|---|
| **Python 3.11+** | 3.11, 3.12, or 3.13+ (tested on Python 3.12 and 3.14) |
| **Git** | To clone the repo or install from GitHub |
| **SurrealDB 2.x** | Via Podman/Docker **or** native `surreal` binary (bound to `127.0.0.1:8010`) |
| **Redis 7.x** *(optional)* | Enables hot Shared Context Window & atomic orchestrator leases (`127.0.0.1:6379`) |
| **GitHub CLI (`gh`)** *(optional)* | Authenticated via `gh auth login`; enables 5 read-only GitHub MCP tools |
| **Tailscale** or **Cloudflare `cloudflared`** *(optional)* | Needed only for remote web agents (Claude Web, Gemini Web, etc.) |

---

## Step 1 — Install CIRCUIT

### Option A — Quick install from PyPI (CLI tools only)

```bash
# Core (API, MCP server, OAuth 2.1 gateway, installer CLI)
pip install cxrcxxt-mcp

# Recommended: include optional Redis Shared Context Window & multi-agent awareness
pip install "cxrcxxt-mcp[awareness]"
```

Installed CLI commands: `circuit-api`, `circuit-mcp`, `circuit-oauth-gateway`, `circuit-install`.

### Option B — Clone from source (recommended for local server + full scripts)

**Windows (PowerShell):**
```powershell
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[awareness,dev]"
```

**Linux / macOS (Bash):**
```bash
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[awareness,dev]"
```

---

## Step 2 — Start Local SurrealDB (Required) & Redis (Optional)

Replace `CHANGE_ME_STRONG_PASSWORD` with a strong random password and store it locally in `.ecb/local_surreal.json` (gitignored):

```json
{
  "username": "ecb_local",
  "password": "CHANGE_ME_STRONG_PASSWORD"
}
```

### Start SurrealDB 2.x on `127.0.0.1:8010` (persistent RocksDB)

**Windows (PowerShell + WSL Podman):**
```powershell
# One-time volume creation & permissions
wsl -d Debian -e sh -c "podman --cgroup-manager=cgroupfs volume create ecb-surreal-local-vol; podman --cgroup-manager=cgroupfs run --rm --user 0 -v ecb-surreal-local-vol:/data --entrypoint /bin/sh docker.io/library/postgres:16-alpine -c 'chown 65532:65532 /data && chmod 0777 /data'"

# Start SurrealDB (loopback only)
$creds = Get-Content '.ecb\local_surreal.json' -Raw | ConvertFrom-Json
wsl -d Debian -e sh -c "exec podman --cgroup-manager=cgroupfs run --rm --name ecb-surreal-local -v ecb-surreal-local-vol:/data -p 127.0.0.1:8010:8000 docker.io/surrealdb/surrealdb:v2 start --user '$($creds.username)' --pass '$($creds.password)' --bind 0.0.0.0:8000 rocksdb:///data/ecb.db"
```

**Linux / macOS (Docker or Podman):**
```bash
docker volume create ecb-surreal-local-vol   # or: podman volume create ecb-surreal-local-vol
docker run -d --name ecb-surreal-local \
  -v ecb-surreal-local-vol:/data \
  -p 127.0.0.1:8010:8000 \
  docker.io/surrealdb/surrealdb:v2 \
  start --user ecb_local --pass CHANGE_ME_STRONG_PASSWORD --bind 0.0.0.0:8000 rocksdb:///data/ecb.db
```

**Native `surreal` binary (alternative, no container needed):**
```bash
surreal start --user ecb_local --pass CHANGE_ME_STRONG_PASSWORD --bind 127.0.0.1:8010 rocksdb://./.ecb/surreal.db
```

> Schema tables, indexes, and the `ecb_en` BM25 full-text analyzer are created **automatically and idempotently** on CIRCUIT startup.

### Start optional Redis 7.x on `127.0.0.1:6379` (hot context window)

Redis stores only hot cache & leases (zero RDB/AOF needed — CIRCUIT rebuilds it automatically from SurrealDB on flush/restart):

```bash
# Docker / Podman (Linux / macOS)
docker run -d --name circuit-redis-local \
  -p 127.0.0.1:6379:6379 \
  docker.io/library/redis:7-alpine redis-server --save '' --appendonly no
```

```powershell
# Windows WSL Podman
wsl -d Debian -e sh -c "exec podman --cgroup-manager=cgroupfs run --rm --name circuit-redis-local -p 127.0.0.1:6379:6379 docker.io/library/redis:7-alpine redis-server --save '' --appendonly no"
```

*(If you skip Redis, set `ECB_REDIS_ENABLED=false` — CIRCUIT falls back cleanly to SurrealDB.)*

---

## Step 3 — Start the CIRCUIT API & Streamable HTTP `/mcp` Server

Set `ECB_PUBLIC_MCP_BASE_URL` to your permanent HTTPS origin from **Step 4** (or omit it for local-only STDIO use).

**Windows (PowerShell):**
```powershell
$creds = Get-Content '.ecb\local_surreal.json' -Raw | ConvertFrom-Json
$env:ECB_SURREALDB_URL = 'ws://127.0.0.1:8010/rpc'
$env:ECB_SURREALDB_NAMESPACE = 'ecb'
$env:ECB_SURREALDB_DATABASE = 'ecb'
$env:ECB_SURREALDB_USERNAME = $creds.username
$env:ECB_SURREALDB_PASSWORD = $creds.password
$env:ECB_AUTH_ENABLED = 'true'
$env:ECB_API_HOST = '127.0.0.1'
$env:ECB_API_PORT = '8000'
$env:ECB_MCP_PATH = '/mcp'
$env:ECB_MCP_STATELESS_HTTP = 'true'
$env:ECB_REDIS_ENABLED = 'true'                      # set 'false' if not running Redis
$env:ECB_REDIS_URL = 'redis://127.0.0.1:6379/0'
$env:ECB_GITHUB_REPO = '<owner>/<repo>'              # optional: enables default gh CLI target
$env:ECB_GITHUB_FRESHNESS_MAX_AGE_SECONDS = '300'    # optional: read-time freshness threshold
$env:ECB_PUBLIC_MCP_BASE_URL = 'https://<your-permanent-domain>'  # from Step 4

python -m apps.api.main   # or: circuit-api
```

**Linux / macOS (Bash):**
```bash
export ECB_SURREALDB_URL='ws://127.0.0.1:8010/rpc'
export ECB_SURREALDB_NAMESPACE='ecb'
export ECB_SURREALDB_DATABASE='ecb'
export ECB_SURREALDB_USERNAME='ecb_local'
export ECB_SURREALDB_PASSWORD='CHANGE_ME_STRONG_PASSWORD'
export ECB_AUTH_ENABLED='true'
export ECB_API_HOST='127.0.0.1'
export ECB_API_PORT='8000'
export ECB_MCP_PATH='/mcp'
export ECB_MCP_STATELESS_HTTP='true'
export ECB_REDIS_ENABLED='true'                      # set 'false' if not running Redis
export ECB_REDIS_URL='redis://127.0.0.1:6379/0'
export ECB_GITHUB_REPO='<owner>/<repo>'              # optional
export ECB_PUBLIC_MCP_BASE_URL='https://<your-permanent-domain>'

python -m apps.api.main   # or: circuit-api
```

### Generate the optional DB backup encryption key
```bash
python scripts/ecb_backup.py init-key --key-file "$HOME/.ecb/backup.key"
```

---

## Step 4 — Expose `/mcp` Over Permanent HTTPS (for Remote Web Agents)

Skip this step if you only use local STDIO IDEs.

### 4A. Start the OAuth 2.1 `/mcp`-only gateway (`127.0.0.1:8050`)

```bash
python -m apps.api.oauth_gateway \
  --host 127.0.0.1 \
  --port 8050 \
  --upstream http://127.0.0.1:8000 \
  --public-base-url https://<your-permanent-domain>
```

*(On Windows PowerShell, put on one line or use `` ` `` as line continuation. CLI alternative: `circuit-oauth-gateway`.)*

This gateway exposes **only** `/health`, `/.well-known/*`, `/oauth/*`, and `/mcp` — internal routes (`/api/v1/*`, `/docs`, `/connections`) return `404`.

### 4B. Publish port `8050` with a permanent HTTPS URL

**Option 1 — Tailscale Funnel *(recommended: free, no domain purchase needed)*:**
1. Install [Tailscale](https://tailscale.com/download) and sign in.
2. Check your permanent hostname (`Self.DNSName`):
   ```bash
   tailscale status --json
   ```
3. Enable Funnel pointing strictly at port `8050`:
   ```bash
   tailscale funnel --bg http://127.0.0.1:8050
   ```
   *(If Funnel isn't enabled on your tailnet yet, open the printed `https://login.tailscale.com/f/funnel?node=...` link and click **Enable**.)*
4. Your permanent HTTPS MCP endpoint is:
   ```text
   https://<device>.<tailnet>.ts.net/mcp
   ```
   *(To disable later: `tailscale funnel --https=443 off`.)*

**Option 2 — Cloudflare Named Tunnel *(free if you own a domain on Cloudflare DNS)*:**
```bash
cloudflared tunnel login
cloudflared tunnel create circuit
cloudflared tunnel route dns circuit circuit.yourdomain.com
```
Save `~/.cloudflared/config.yml`:
```yaml
tunnel: <TUNNEL-UUID>
credentials-file: <PATH-TO>/<TUNNEL-UUID>.json
ingress:
  - hostname: circuit.yourdomain.com
    service: http://127.0.0.1:8050
  - service: http_status:404
```
Run `cloudflared tunnel ingress validate && cloudflared tunnel run circuit`.  
Your permanent endpoint is `https://circuit.yourdomain.com/mcp`.

*(See [docs/permanent-https-tunnel.md](docs/permanent-https-tunnel.md) for full details. Quick Tunnels `trycloudflare.com` rotate hostnames on every restart and are only for quick experiments.)*

---

## Step 5 — Connect Any AI Agent

### A. Local IDEs (STDIO — Antigravity, Claude Code, Cursor, VS Code)

Use the OS-aware installer (creates timestamped backups and preserves existing MCP servers):

**Windows (PowerShell):**
```powershell
# Preview changes (no writes)
.\install\install.ps1 -Action install -DryRun

# Configure all supported local IDEs (or pass a subset)
.\install\install.ps1 -Action install -Clients "antigravity,claude-code,cursor,vscode"
```

**Linux / macOS (Bash):**
```bash
# Preview changes
sh install/install.sh install --dry-run

# Configure selected local IDEs
sh install/install.sh install --clients antigravity,claude-code,cursor,vscode
```

**Direct Python CLI (any OS):**
```bash
python install/install.py install \
  --clients antigravity,claude-code,cursor,vscode \
  --surreal-url ws://127.0.0.1:8010/rpc \
  --yes
```

**Manual config for any generic STDIO MCP client** (replace paths with your machine's paths):
```json
{
  "mcpServers": {
    "circuit": {
      "command": "/path/to/circuit/.venv/bin/python",
      "args": ["-m", "apps.mcp.main"],
      "cwd": "/path/to/circuit",
      "env": {
        "ECB_SURREALDB_URL": "ws://127.0.0.1:8010/rpc",
        "ECB_SURREALDB_NAMESPACE": "ecb",
        "ECB_SURREALDB_DATABASE": "ecb"
      }
    }
  }
}
```
*(For Windows, use `C:\\path\\to\\circuit\\.venv\\Scripts\\python.exe`. For VS Code `.vscode/mcp.json`, use root key `"servers"` and add `"type": "stdio"`.)*

For Antigravity specifically, you can also run:
```bash
python scripts/configure_antigravity_mcp.py --surreal-url ws://127.0.0.1:8010/rpc --namespace ecb --database ecb
# Add --apply --replace-existing after reviewing the dry-run output.
```

---

### B. Claude Web (Connector + Optional Marketplace Plugin)

1. In **Claude Web → Settings → Connectors → Add custom connector**:
   - **Name:** `CIRCUIT`
   - **URL:** `https://<your-permanent-domain>/mcp`
   - **Auth:** OAuth (dynamic client registration + PKCE `S256` auto-discovered)
2. Click **Connect** → approve via **Approve on This Computer (One Click)** on `http://127.0.0.1:8000/connections`.
3. *(Optional)* Add the CIRCUIT skill plugin in **Claude → Plugins → Add marketplace**:
   - Repository: `callmetechnophile/circuit` (uses `.claude-plugin/marketplace.json` & `plugin/.claude-plugin/plugin.json`).
   - *(Note: Anthropic's plugin SDK currently ignores custom `icon` keys in `plugin.json`, so Claude Web shows a letter badge.)*

---

### C. Google Gemini (Gemini Web Connected Apps & Gemini Enterprise)

1. Open **Gemini → Connected Apps / Extensions → Add custom MCP app**.
2. Set:
   - **Name:** `CIRCUIT`
   - **MCP Server URL:** `https://<your-permanent-domain>/mcp` (Streamable HTTP)
   - **Authentication:** OAuth 2.0 / 2.1 (auto-discovered via `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-authorization-server`)
3. Complete sign-in by clicking **Approve on This Computer (One Click)** in the local browser page.
4. Refresh the tool list in Gemini to confirm all `75` tools appear.

---

### D. ChatGPT Web (OpenAI Secure MCP Tunnel)

1. Issue a scoped least-privilege key for `chatgpt-web`:
   ```bash
   python scripts/circuit_key.py chatgpt-web --project-id <PROJECT_UUID> --role agent
   ```
   Save the full header `Authorization: Bearer <KEY>` into `.ecb/chatgpt_auth_header.txt` (gitignored).
2. Store `CONTROL_PLANE_TUNNEL_ID` and `CONTROL_PLANE_API_KEY` from your OpenAI tunnel setup in `.ecb/tunnel_secrets.json` (gitignored).
3. Run `tunnel-client` pointing at local `http://127.0.0.1:8000/mcp`:
   ```powershell
   $tsec = Get-Content '.ecb\tunnel_secrets.json' -Raw | ConvertFrom-Json
   $env:CONTROL_PLANE_TUNNEL_ID = $tsec.CONTROL_PLANE_TUNNEL_ID
   $env:CONTROL_PLANE_API_KEY = $tsec.CONTROL_PLANE_API_KEY
   tunnel-client run `
     --control-plane.tunnel-id $env:CONTROL_PLANE_TUNNEL_ID `
     --mcp.server-url 'http://127.0.0.1:8000/mcp' `
     --mcp.oauth-discovery disabled `
     --mcp.extra-headers 'Authorization: file:.ecb/chatgpt_auth_header.txt' `
     --mcp.discovery-extra-headers 'Authorization: file:.ecb/chatgpt_auth_header.txt' `
     --health.listen-addr '127.0.0.1:8090'
   ```
4. Register the tunnel connector in ChatGPT Web and confirm `project_list` succeeds.

---

### E. Meta Muse / Any Generic Remote HTTP MCP Client

1. Issue a scoped Bearer token (copies to clipboard; never prints unless `--show` is passed):
   ```bash
   python scripts/circuit_key.py generic-http --project-id <PROJECT_UUID> --role agent
   # (or replace `generic-http` with `meta-muse`, `claude-web`, `gemini-enterprise`)
   ```
2. Configure your client for:
   - **Transport:** `streamable-http`
   - **URL:** `https://<your-permanent-domain>/mcp`
   - **Header:** `Authorization: Bearer <KEY>`

---

## Step 6 — First-Use Commands (Any Connected Agent)

Once connected, use these natural-language commands in any chat:

| Command | Purpose |
|---|---|
| `CIRCUIT start` | Checks connected accounts + SurrealDB & Redis + optional GitHub, then asks you to assign each account **`work: <job>`** or **`idle`** before running the autonomous loop |
| `CIRCUIT connect web` | Links DB + Redis + read-only GitHub and mints/reuses a persistent **`chat_<20 hex>`** ID |
| `CIRCUIT retrieve <chat-id>` *(or bare `chat_...`)* | Restores that exact earlier chat (auto-rebuilds from SurrealDB if Redis was wiped) and continues autonomously |
| `CIRCUIT delete <chat-id>` | Soft-deletes that persistent `chat_...` ID and purges its Redis cache |
| `CIRCUIT connect` | Generates a 5-min ephemeral `cir_...` pairing code for 1-to-1 IDE ↔ Web pairing |
| `CIRCUIT join cir_...` | Auto-links both sessions and confirms on both sides |
| `CIRCUIT disconnect` | Closes both linked sessions and clears the pairing state |
| `CIRCUIT backup` | Returns sanitized chat JSON for client-side upload to Google Drive **`CIRCUIT-Backups/`** |

---

## Step 7 — Verify Everything Works

### Local installer & tests
```bash
python install/install.py check
ruff check ecb adapters apps contracts scripts tests install
mypy ecb adapters apps contracts scripts
pytest tests/unit -v
python scripts/package_plugin.py --validate-only
```

### Public HTTPS security & MCP verification
Replace `$BASE` with `https://<your-permanent-domain>`:
```bash
# 1. Gateway health -> 200 {"status":"ok"}
curl -i "$BASE/health"

# 2. OAuth metadata -> 200 with issuer/resource matching $BASE
curl -s "$BASE/.well-known/oauth-protected-resource/mcp"
curl -s "$BASE/.well-known/oauth-authorization-server"

# 3. Unauthenticated /mcp -> 401 with WWW-Authenticate header
curl -i -X POST "$BASE/mcp" -H "Content-Type: application/json" -d '{}'

# 4. Internal routes MUST be blocked -> 404
curl -i "$BASE/api/v1/projects"
curl -i "$BASE/docs"

# 5. Authenticated tools/list -> 200 with 75 tools
curl -s -X POST "$BASE/mcp" \
  -H "Authorization: Bearer <YOUR_SCOPED_KEY>" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' | head -c 500
```

---

## Upgrade & Uninstall

```bash
# Upgrade CIRCUIT from PyPI
pip install --upgrade "cxrcxxt-mcp[awareness]"

# Upgrade local IDE configs (preserves backups & unrelated MCP servers)
python install/install.py upgrade --clients antigravity,claude-code,cursor,vscode --yes

# Uninstall local IDE configs cleanly
python install/install.py uninstall --clients antigravity,claude-code,cursor,vscode --yes
```

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `401 Unauthorized` on `/mcp` | Token missing, expired, or revoked — re-authorize via OAuth or issue a fresh key with `scripts/circuit_key.py`. |
| `FORBIDDEN: Admin role required` | Non-admin agents cannot call `backup_list`/`backup_create` (SurrealDB admin backups). For persistent chats use `retrieve_chat` (`CIRCUIT retrieve <chat-id>`). |
| Web agent can't find new tools (`connect_web`, `retrieve_chat`, `orchestrator_start`) | Refresh/re-sync the **CIRCUIT** connector in that web client's settings so it pulls the latest `75`-tool schema and server `instructions`. |
| Redis unavailable / `degraded_unreachable` | Start Redis on `127.0.0.1:6379` (or set `ECB_REDIS_ENABLED=false`). Durable SurrealDB remains intact and rebuilds Redis automatically. |
| `trycloudflare.com` URL broke after restart | Switch to **Tailscale Funnel** or a **Cloudflare Named Tunnel** (Step 4B). |
| `gh` CLI tools unavailable | Install `gh`, run `gh auth login`, and set `ECB_GITHUB_REPO=<owner>/<repo>`. |
| `backup_conversation` doesn't upload automatically | By design, backups are client-driven (`ready_for_drive_upload`): your connected Google Drive tool in Antigravity or Web uploads the returned sanitized JSON to `CIRCUIT-Backups/`. |

---

## More Documentation

- [README.md](README.md) — Overview & architecture diagrams
- [docs/permanent-https-tunnel.md](docs/permanent-https-tunnel.md) — Tailscale Funnel & Cloudflare Named Tunnel guide
- [docs/setup.md](docs/setup.md) — Local SurrealDB setup & SQLite migration
- [docs/multi-agent-awareness-v0.1.md](docs/multi-agent-awareness-v0.1.md) — Multi-agent awareness & Redis design
- [docs/web-connect-and-chat-id-spec.md](docs/web-connect-and-chat-id-spec.md) — Persistent `chat_id` spec
- [docs/autonomous-orchestrator-spec.md](docs/autonomous-orchestrator-spec.md) — General autonomous orchestrator spec
- [docs/security.md](docs/security.md) · [docs/operations.md](docs/operations.md) · [docs/backup-and-recovery.md](docs/backup-and-recovery.md)
