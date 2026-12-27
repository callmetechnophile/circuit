<p align="center">
  <img src="https://raw.githubusercontent.com/callmetechnophile/circuit/main/plugin/assets/circuit-logo.png" width="112" height="112" alt="CIRCUIT logo" />
</p>

<h1 align="center">CIRCUIT</h1>

<p align="center">
  <strong>Connect web AI agents to local IDEs — over MCP.</strong>
</p>

<p align="center">
  <a href="https://github.com/callmetechnophile/circuit/releases/tag/v1.1.0"><img src="https://img.shields.io/github/v/release/callmetechnophile/circuit?style=for-the-badge&color=0ea5e9" alt="Release v1.1.0"></a>
  <a href="https://github.com/callmetechnophile/circuit/actions/workflows/plugin-release.yml"><img src="https://img.shields.io/github/actions/workflow/status/callmetechnophile/circuit/plugin-release.yml?branch=main&style=for-the-badge&label=CI" alt="CI Status"></a>
  <img src="https://img.shields.io/badge/MCP-75%20tools-6366f1?style=for-the-badge" alt="75 MCP Tools">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/SurrealDB-2.x-ff00a0?style=for-the-badge" alt="SurrealDB 2.x">
  <img src="https://img.shields.io/badge/Redis-7.x%20(optional)-dc382d?style=for-the-badge&logo=redis&logoColor=white" alt="Redis 7.x optional">
  <a href="https://pypi.org/project/cxrcxxt-mcp/"><img src="https://img.shields.io/pypi/v/cxrcxxt-mcp?style=for-the-badge&color=3775a9&logo=pypi&logoColor=white" alt="PyPI cxrcxxt-mcp"></a>
  <a href="https://github.com/callmetechnophile/circuit/blob/main/plugin/LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge" alt="MIT License"></a>
</p>

<p align="center">
  <a href="https://github.com/callmetechnophile/circuit/releases/download/v1.1.0/circuit-v1.1.0.zip"><img src="https://img.shields.io/badge/Download-circuit--v1.1.0.zip-f97316?style=for-the-badge&logo=github" alt="Download circuit-v1.1.0.zip"></a>
  <a href="#-quick-install"><img src="https://img.shields.io/badge/Quick%20Install-Windows%20%7C%20Linux-111827?style=for-the-badge" alt="Quick Install"></a>
  <a href="#-permanent-https-url-tailscale-funnel"><img src="https://img.shields.io/badge/Permanent%20HTTPS-Tailscale%20Funnel-111827?style=for-the-badge" alt="Permanent HTTPS via Tailscale Funnel"></a>
</p>

---

## 🏗️ How It Works

```mermaid
flowchart LR
    subgraph Web["☁️ Web Agents"]
        CG["ChatGPT Web"]
        CL["Claude Web"]
        GM["Gemini Web / Enterprise"]
    end

    subgraph Edge["🔒 Secure Ingress"]
        OAI["OpenAI MCP Tunnel"]
        TS["Tailscale Funnel / Named CF\nPermanent HTTPS"]
        GW["OAuth 2.1 Gateway\n127.0.0.1:8050"]
    end

    subgraph Local["💻 Your Machine (Loopback Only)"]
        API["CIRCUIT API /mcp\n127.0.0.1:8000"]
        MCP["Shared MCP Core\n75 Tools"]
        RD[("Redis Hot Window\n127.0.0.1:6379")]
        DB[("SurrealDB\n127.0.0.1:8010")]
        GH["Read-Only gh CLI"]
    end

    subgraph IDE["🧑‍💻 Local IDEs"]
        AG["Antigravity / Cursor\nVS Code / Claude Code"]
    end

    CG --> OAI --> API
    CL --> TS --> GW --> API
    GM --> TS
    API --> MCP
    AG <-->|"STDIO"| MCP
    MCP <--> RD
    MCP <--> DB
    MCP --> GH
```

| Layer | Role | Default Bind |
|---|---|---|
| **CIRCUIT API** | FastAPI + Streamable HTTP `/mcp` + UI | `127.0.0.1:8000` |
| **OAuth Gateway** | Public HTTPS `/mcp` facade (PKCE + DCR) | `127.0.0.1:8050` |
| **SurrealDB** | Durable local persistent store (never exposed) | `127.0.0.1:8010` |
| **Redis *(optional)*** | Hot shared context window & leases (rebuilt from DB) | `127.0.0.1:6379` |
| **Connections UI** | One-click OAuth approval & setup | `http://127.0.0.1:8000/connections` |

---

## ⚡ Quick Install

### PyPI (`cxrcxxt-mcp`)

```bash
# Core CIRCUIT (API, MCP server, OAuth 2.1 gateway, installer CLI)
pip install cxrcxxt-mcp

# With optional Redis Shared Context Window & multi-agent awareness extra
pip install "cxrcxxt-mcp[awareness]"
```

CLI entry points installed: `circuit-api`, `circuit-mcp`, `circuit-oauth-gateway`, `circuit-install`.

### From GitHub

```bash
pip install "git+https://github.com/callmetechnophile/circuit.git"
```

---

### 🪟 Windows (PowerShell)

```powershell
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[awareness,dev]"

# Preview & configure local IDEs (creates backups, preserves existing servers)
.\install\install.ps1 -Action install -DryRun
.\install\install.ps1 -Action install -Clients "antigravity,claude-code,cursor,vscode"

# Start local SurrealDB (127.0.0.1:8010) + optional Redis (127.0.0.1:6379), then launch
python -m apps.api.main
```

### 🐧 Linux / macOS (Bash)

```bash
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[awareness,dev]"

# Preview & configure local IDEs (creates backups, preserves existing servers)
sh install/install.sh install --dry-run
sh install/install.sh install --clients antigravity,claude-code,cursor,vscode

# Start local SurrealDB (127.0.0.1:8010) + optional Redis (127.0.0.1:6379), then launch
python -m apps.api.main
```

> [!TIP]
> Check install health anytime: `python install/install.py check`  
> Remove safely: `python install/install.py uninstall`

---

## 🔒 Permanent HTTPS URL (Tailscale Funnel)

Skip rotating `trycloudflare.com` URLs — get a **free permanent HTTPS URL** with zero domain purchase using [Tailscale Funnel](https://github.com/callmetechnophile/circuit/blob/main/docs/permanent-https-tunnel.md):

```powershell
# 1. Expose ONLY the local OAuth 2.1 /mcp-only gateway (port 8050)
tailscale funnel --bg http://127.0.0.1:8050

# 2. Point CIRCUIT & OAuth gateway at your permanent https://<device>.<tailnet>.ts.net URL
$env:ECB_PUBLIC_MCP_BASE_URL = 'https://<device>.<tailnet>.ts.net'
$env:ECB_REDIS_ENABLED = 'true'
$env:ECB_REDIS_URL = 'redis://127.0.0.1:6379/0'
python -m apps.api.main

# Separate terminal:
python -m apps.api.oauth_gateway --host 127.0.0.1 --port 8050 --upstream http://127.0.0.1:8000 --public-base-url https://<device>.<tailnet>.ts.net
```

Register **`https://<device>.<tailnet>.ts.net/mcp`** once in **Claude Web** and **Gemini Web** (OAuth).  
Prefer your own domain? See the **Cloudflare Named Tunnel** guide in [docs/permanent-https-tunnel.md](https://github.com/callmetechnophile/circuit/blob/main/docs/permanent-https-tunnel.md).

---

## 🧩 Claude Plugin Marketplace

Add `callmetechnophile/circuit` directly in **Claude → Plugins → Add marketplace**:
- Root manifest: `.claude-plugin/marketplace.json`
- Plugin manifest: `plugin/.claude-plugin/plugin.json`
- Skill: `plugin/skills/circuit/SKILL.md`

*(Note: Anthropic's plugin SDK currently ignores custom `icon` keys in `plugin.json`, so Claude Web displays a letter fallback even though the official logo ships in `plugin/assets/circuit-logo.png`, MCP `serverInfo.icons`, and the OAuth consent page.)*

---

## 🔗 Commands & Autonomous Orchestration

| Command | Tool | Behavior |
|---|---|---|
| `CIRCUIT start` | `orchestrator_start` | Checks all connected accounts + live SurrealDB & Redis + optional GitHub, then asks you to assign each account **`work: <job>`** or **`idle`** before starting |
| `CIRCUIT connect web` | `connect_web` | Connects DB + Redis + read-only GitHub and mints/reuses a persistent **`chat_<20 hex>`** ID |
| `CIRCUIT retrieve <chat-id>` *(or bare `chat_...`)* | `retrieve_chat` | Restores exact earlier chat (rebuilds from SurrealDB if Redis was wiped) with read-time `github_freshness` and triggers autonomous handoff |
| `CIRCUIT delete <chat-id>` | `delete_chat` | Soft-deletes the persistent `chat_...` ID and purges its Redis cache |
| `CIRCUIT connect` | `pair_conversation` | Generates a 5-min ephemeral `cir_...` pairing code (`pair_hash` scrubbed on join) |
| `CIRCUIT join cir_...` | `join_conversation` | Auto-links both sessions and confirms on both sides |
| `CIRCUIT disconnect` | `disconnect_conversation` | Closes both linked sessions immediately |
| `CIRCUIT backup` | `backup_conversation` | Exports sanitized chat JSON for client-side upload to Google Drive **`CIRCUIT-Backups/`** |

### Shared Redis Context Window & Read-Only GitHub (`gh`)
- **Delta-only reads:** `context_window_get(since_seq=N)` returns only new turns + `empty_delta`, `cursor_ahead`, and `token_metrics.savings_basis` (automatically rebuilds from SurrealDB after a Redis flush).
- **Authoritative GitHub freshness:** `github_status`, `github_prs`, `github_ci_runs`, `github_ci_logs`, and `github_issues` use allowlisted read-only `gh` commands (`shell=False`, repo-locked, redacted). `branch_head()` checks the live branch ref via `gh api` and returns top-level `github_freshness` (`fresh` / `stale` / `head_unknown` / `missing`) on **every** read.

---

## 🌐 Platform Matrix

| Platform | Transport | Status |
|---|---|---|
| **Antigravity** | Local `STDIO` | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **ChatGPT Web** | OpenAI Secure MCP Tunnel | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Claude Web** | Streamable HTTP + OAuth 2.1 + Marketplace | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Gemini Enterprise** | Streamable HTTP + One-Click OAuth | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Gemini Consumer** | Streamable HTTP + OAuth 2.1 (Connected Apps) | ![Supported](https://img.shields.io/badge/Supported-0ea5e9?style=flat-square) |
| **Generic MCP HTTP** | Streamable HTTP + Bearer | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Meta Muse** | Remote MCP config | ![Generated](https://img.shields.io/badge/Config%20Ready-f59e0b?style=flat-square) |

---

## 🧩 Capabilities (75 MCP Tools)

```mermaid
flowchart TD
    C["CIRCUIT MCP Surface (75 Tools)"]
    C --> P["Projects & Workspaces (7)"]
    C --> X["Context, Specs & Decisions (14)"]
    C --> T["Continuous Tunnel & Pairing (15)"]
    C --> A["Awareness, Redis Window & Web Chats (10)"]
    C --> O["Autonomous Orchestrator (4)"]
    C --> G["Read-Only GitHub CLI (5)"]
    C --> E["Handoffs, Reports, Audit & Conflicts (12)"]
    C --> B["Encrypted DB & Chat Backups (8)"]
```

---

## 📦 Release Download & Verify

Download **`circuit-v1.1.0.zip`** from [**Releases → v1.1.0**](https://github.com/callmetechnophile/circuit/releases/tag/v1.1.0):

| File | Link |
|---|---|
| **`circuit-v1.1.0.zip`** | [Download ZIP](https://github.com/callmetechnophile/circuit/releases/download/v1.1.0/circuit-v1.1.0.zip) |
| **`SHA256SUMS.txt`** | [Download Checksums](https://github.com/callmetechnophile/circuit/releases/download/v1.1.0/SHA256SUMS.txt) |

```bash
# Linux / macOS
sha256sum -c SHA256SUMS.txt
```
```powershell
# Windows PowerShell
Get-FileHash .\circuit-v1.1.0.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

---

## 🛡️ Security at a Glance

```mermaid
flowchart LR
    PUB["Public HTTPS\n/mcp · /oauth/* · /.well-known/* · /health"]
    BLK["Blocked (404)\n/api/v1/* · /docs · /connections"]
    DB["Loopback Only\nSurrealDB 127.0.0.1:8010\nRedis 127.0.0.1:6379"]

    PUB --> GW["Auth + RBAC + Rate Limits"]
    GW --> DB
```

- SurrealDB, Redis, and IDE ports are **never** exposed to the internet.
- OAuth 2.1 PKCE + SHA-256 Bearer keys, project isolation, secret redaction, and audit trails.
- `gh` CLI tools are strictly read-only, allowlisted, `shell=False`, and repo-locked.
- Frozen decisions are immutable (explicit supersession only).

---

## 📚 Docs

| Guide | Link |
|---|---|
| Permanent HTTPS (Tailscale / Cloudflare) | [docs/permanent-https-tunnel.md](https://github.com/callmetechnophile/circuit/blob/main/docs/permanent-https-tunnel.md) |
| Setup & SurrealDB | [docs/setup.md](https://github.com/callmetechnophile/circuit/blob/main/docs/setup.md) |
| Multi-Agent Awareness & Redis | [docs/multi-agent-awareness-v0.1.md](https://github.com/callmetechnophile/circuit/blob/main/docs/multi-agent-awareness-v0.1.md) |
| Persistent `chat_id` & Web Mesh | [docs/web-connect-and-chat-id-spec.md](https://github.com/callmetechnophile/circuit/blob/main/docs/web-connect-and-chat-id-spec.md) |
| Autonomous Orchestrator | [docs/autonomous-orchestrator-spec.md](https://github.com/callmetechnophile/circuit/blob/main/docs/autonomous-orchestrator-spec.md) |
| MCP Tools & API | [docs/mcp-and-api.md](https://github.com/callmetechnophile/circuit/blob/main/docs/mcp-and-api.md) |
| Backup & Recovery | [docs/backup-and-recovery.md](https://github.com/callmetechnophile/circuit/blob/main/docs/backup-and-recovery.md) |
| Security & Operations | [docs/security.md](https://github.com/callmetechnophile/circuit/blob/main/docs/security.md) · [docs/operations.md](https://github.com/callmetechnophile/circuit/blob/main/docs/operations.md) |
| Compatibility Matrix | [ecb/m8-platform-compatibility-matrix.md](https://github.com/callmetechnophile/circuit/blob/main/ecb/m8-platform-compatibility-matrix.md) |

---

<p align="center">
  <sub>Previously developed as <strong>ECB / Engineering Context Bridge</strong> — see <a href="https://github.com/callmetechnophile/circuit/blob/main/docs/rebranding-audit.md">rebranding audit</a>.</sub>
</p>
