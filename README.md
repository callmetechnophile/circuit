<p align="center">
  <img src="https://raw.githubusercontent.com/callmetechnophile/circuit/main/plugin/assets/circuit-logo.png" width="112" height="112" alt="CIRCUIT logo" />
</p>

<h1 align="center">CIRCUIT</h1>

<p align="center">
  <strong>Connect web AI agents to local IDEs — over MCP.</strong>
</p>

<p align="center">
  <a href="https://github.com/callmetechnophile/circuit/releases/tag/circuit-cuprum_v1.0.0"><img src="https://img.shields.io/github/v/release/callmetechnophile/circuit?style=for-the-badge&color=0ea5e9" alt="Release circuit-cuprum_v1.0.0"></a>
  <a href="https://github.com/callmetechnophile/circuit/actions/workflows/plugin-release.yml"><img src="https://img.shields.io/github/actions/workflow/status/callmetechnophile/circuit/plugin-release.yml?branch=main&style=for-the-badge&label=CI" alt="CI Status"></a>
  <img src="https://img.shields.io/badge/MCP-102%20tools-6366f1?style=for-the-badge" alt="102 MCP Tools">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/SurrealDB-2.x-ff00a0?style=for-the-badge" alt="SurrealDB 2.x">
  <img src="https://img.shields.io/badge/Redis-7.x%20(optional)-dc382d?style=for-the-badge&logo=redis&logoColor=white" alt="Redis 7.x optional">
  <a href="https://pypi.org/project/cxrcxxt-mcp/"><img src="https://img.shields.io/pypi/v/cxrcxxt-mcp?style=for-the-badge&color=3775a9&logo=pypi&logoColor=white" alt="PyPI cxrcxxt-mcp"></a>
  <a href="https://github.com/callmetechnophile/circuit/blob/main/plugin/LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge" alt="MIT License"></a>
</p>

<p align="center">
  <a href="https://github.com/callmetechnophile/circuit/releases/download/circuit-cuprum_v1.0.0/circuit-cuprum_v1.0.0.zip"><img src="https://img.shields.io/badge/Download-circuit--cuprum__v1.0.0.zip-f97316?style=for-the-badge&logo=github" alt="Download circuit-cuprum_v1.0.0.zip"></a>
  <a href="install.md"><img src="https://img.shields.io/badge/Install%20Guide-install.md-111827?style=for-the-badge" alt="Complete Install Guide"></a>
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
        MCP["Shared MCP Core\n91 Tools"]
        RD[("Redis Hot Window\n127.0.0.1:6379")]
        DB[("SurrealDB\n127.0.0.1:8010")]
        GH["Read-Only gh CLI"]
        CP["Cuprum MCP Bridge\n(fail-closed, 16 tools)"]
        SR["Skill Router Bridge\n(3,333+ skills, 11 tools)"]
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
    MCP -.->|"stdio / loopback"| CP
    MCP -.->|"stdio / portable index"| SR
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

### PyPI (`cxrcxxt-mcp` v1.2.0)

```bash
# Core CIRCUIT (API, MCP server, OAuth 2.1 gateway, Skill Router bridge, installer CLI)
pip install cxrcxxt-mcp==1.2.0

# With optional Redis Shared Context Window & multi-agent awareness extra
pip install "cxrcxxt-mcp[awareness]==1.2.0"
```

## 🧠 Skill Router × SurrealDB MoE Bridge (11 Tools)

CIRCUIT connects connected web & IDE agents to the full [Skill Router](https://github.com/callmetechnophile/skills) catalogue (`3,333+` skills) **without installing thousands of skills on each platform**.

- **Specific single-skill activation:**
  ```text
  circuit --skills --activate "<skill-name>"
  ```
  Calls `activate_skills(skill_name="<skill-name>")` and activates **only** that skill (SHA-256 verified).
- **Automatic router mode (default):**
  ```text
  circuit --skills --activate
  ```
  Activates the Skill Router so the connected platform (ChatGPT, Gemini Web, Claude, etc.) inspects conversation context, calls `route_task` / `search_skills` against `registry/skill-index.json`, and lazily loads only the selected skill(s) via `load_skill`.
- **11 tools:** `activate_skills`, `search_skills`, `get_skill`, `load_skill`, `route_task`, `resolve_skill_dependencies`, `list_skills`, `execute_skill`, `get_skill_version`, `get_routing_history`, `refresh_skill_registry` (admin/maintainer-only).
- **Automatic resilient fallback:** Uses the live `skill-router mcp` SurrealDB backend first, and seamlessly falls back to `registry/skill-index.json` + preserved `SKILL.md` files on disk if the exclusive `SurrealKv` lock is held by another local MCP session.
- **Docs:** [docs/skill-router-mcp-integration.md](docs/skill-router-mcp-integration.md) · [docs/tailscale-chatgpt-gemini-setup.md](docs/tailscale-chatgpt-gemini-setup.md) · [docs/skill-router-bootstrap.md](docs/skill-router-bootstrap.md)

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

## 🧩 Complete MCP Tool Reference (91 Tools)

```mermaid
flowchart TD
    C["CIRCUIT MCP Surface (91 Tools)"]
    C --> P["Projects & Workspaces (7)"]
    C --> S["Specs & Decisions (9)"]
    C --> X["Context Records (5)"]
    C --> E["Handoffs, Evidence & Reports (8)"]
    C --> A0["Conflicts, Sync & Audit (4)"]
    C --> T["Tunnel & Pairing (15)"]
    C --> A["Awareness & Redis Window (10)"]
    C --> W["Persistent Web Chats (3)"]
    C --> O["Autonomous Orchestrator (4)"]
    C --> G["Read-Only GitHub CLI (5)"]
    C --> B["DB & Chat Backups (5)"]
    C --> CP["Cuprum MCP Bridge (16)"]
```

### 1. Projects & Workspaces (7)

| Tool | Access | Purpose |
|---|---|---|
| `project_list` | Read | List all projects accessible to the authenticated client. |
| `project_get` | Read | Retrieve a single project by UUID (enforces project isolation). |
| `project_register` | Write | Register a new isolated engineering project. |
| `project_update` | Write | Update project metadata with optimistic concurrency control. |
| `workspace_list` | Read | List registered workspaces accessible to the caller. |
| `workspace_register` | Write | Bind a local workspace path and/or canonical repo URL to a project. |
| `workspace_resolve` | Read | Resolve a local path or repo URL to its bound project. |

### 2. Specifications & Decisions (9)

| Tool | Access | Purpose |
|---|---|---|
| `spec_get` | Read | Retrieve a specification by UUID. |
| `spec_publish` | Write | Create a new specification (`DRAFT` or `PROPOSED`) inside a project. |
| `spec_transition` | Write | Transition a specification's lifecycle state. |
| `spec_supersede` | Write | Explicitly supersede a specification with a new revision while preserving history. |
| `decision_list` | Read | List engineering decisions in a project (optional lifecycle-state filter). |
| `decision_get` | Read | Retrieve a single engineering decision by UUID (including frozen/superseded state). |
| `decision_create` | Write | Create a new engineering decision (`DRAFT` or `PROPOSED`). |
| `decision_transition` | Write | Transition a decision's lifecycle state (`FROZEN` decisions are immutable). |
| `decision_supersede` | Write | Explicitly supersede a decision with a new revision while preserving lineage. |

### 3. Versioned Context Records (5)

| Tool | Access | Purpose |
|---|---|---|
| `context_get` | Read | Retrieve a context record by UUID. |
| `context_history` | Read | Retrieve full revision history for a context key or lineage ID. |
| `context_publish` | Write | Publish a new context record (or a new revision if the key already exists). |
| `context_revise` | Write | Create a new revision of an existing context record. |
| `context_search` | Read | BM25 full-text search across latest context records scoped to one project. |

### 4. Handoffs, Evidence & Reports (8)

| Tool | Access | Purpose |
|---|---|---|
| `handoff_create` | Write | Create an implementation handoff record inside a project. |
| `handoff_get` | Read | Retrieve a handoff by UUID. |
| `handoff_status` | Write | Update handoff status using optimistic concurrency and state validation. |
| `implementation_report` | Write | Record an append-only implementation report linked to commit provenance. |
| `test_report` | Write | Record an append-only test run capturing executed verification results. |
| `experiment_publish` | Write | Publish an append-only experiment separating simulated vs. measured evidence. |
| `git_commit_lookup` | Read | Look up recorded reports, tests, and experiments linked to a commit SHA. |
| `architecture_review` | Read | Run deterministic evidence-vs-requirements review (suggestions, not verified facts). |

### 5. Conflicts, Sync & Audit Trail (4)

| Tool | Access | Purpose |
|---|---|---|
| `conflict_list` | Read | List preserved sync/revision conflicts for a project. |
| `conflict_resolve` | Write | Record an explicit audited resolution for a preserved conflict. |
| `sync_status` | Read | Inspect historical provenance/sync status and open conflicts (cloud sync retired). |
| `audit_query` | Read | Query append-only audit events scoped to authorized projects. |

### 6. Continuous Tunnel & 1-to-1 Pairing (15)

| Tool | Access | Purpose |
|---|---|---|
| `create_session` | Write | Create a persistent project-scoped tunnel session for the caller. |
| `get_session` | Read | Retrieve a tunnel session and refresh its liveness status. |
| `heartbeat` | Write | Record a client liveness heartbeat and extend session TTL. |
| `resume_session` | Write | Reconnect an active/disconnected session and recover pending ordered messages. |
| `close_session` | Write | Explicitly close and terminate a persistent tunnel session. |
| `list_sessions` | Read | List tunnel sessions in a project with optional status/client filter. |
| `message_send` | Write | Persist and enqueue an ordered message with at-least-once delivery semantics. |
| `message_receive` | Read | Receive pending queued messages addressed to the authenticated client. |
| `message_wait` | Read | Bounded long-poll waiting for queued messages (universal MCP fallback). |
| `message_acknowledge` | Write | Idempotently acknowledge receipt of a delivered tunnel message. |
| `message_status` | Read | Inspect delivery status, retry count, attempts, and acknowledgements. |
| `message_resume` | Read | Recover unacknowledged ordered messages after a disconnect or restart. |
| `pair_conversation` | Write | **`CIRCUIT connect`** — generates a 5-min `cir_...` hash + copyable `CIRCUIT join` prompt. |
| `join_conversation` | Write | **`CIRCUIT join cir_...`** — verifies DB hash, links both peers, and scrubs the code. |
| `disconnect_conversation` | Write | **`CIRCUIT disconnect`** — closes both linked sessions and clears pairing state. |

### 7. Multi-Agent Awareness & Redis Shared Context Window (10)

| Tool | Access | Purpose |
|---|---|---|
| `agent_register` | Write | Register a project-scoped agent identity (distinct from transport `session_id`). |
| `agent_heartbeat` | Write | Refresh advisory Redis TTL presence without mutating durable task status. |
| `agent_list` | Read | List registered agents with live/stale presence and durable self-reported progress. |
| `agent_progress_publish` | Write | Publish durable self-reported progress to SurrealDB and Redis Streams. |
| `agent_finding_publish` | Write | Publish an append-only attributed finding (conflicts remain preserved separately). |
| `awareness_snapshot` | Read | Retrieve consolidated snapshot of peers, tasks, progress, findings, blockers & cursor. |
| `awareness_events_replay` | Read | Replay ordered awareness events from cursor (Redis Streams with SurrealDB fallback). |
| `context_window_append` | Write | Append a redacted turn to the shared Redis context window (mirrored in SurrealDB). |
| `context_window_get` | Read | Read token-budgeted shared Redis context (delta-only when `since_seq > 0`, includes `github_freshness`). |
| `context_window_compact` | Write | Compact older turns into the rolling summary and trim the hot Redis window. |

### 8. Persistent Web Chat Mesh (3)

| Tool | Access | Purpose |
|---|---|---|
| `connect_web` | Write | **`CIRCUIT connect web`** — links SurrealDB + Redis + GitHub and mints/reuses a persistent `chat_<20 hex>` ID. |
| `retrieve_chat` | Read | **`CIRCUIT retrieve <chat-id>`** (or bare `chat_...`) — restores exact earlier chat with `github_freshness` and `autonomous_directive`. |
| `delete_chat` | Write | **`CIRCUIT delete <chat-id>`** — soft-deletes a persistent `chat_...` ID and purges its hot Redis keys. |

### 9. Autonomous Multi-Account Orchestrator (4)

| Tool | Access | Purpose |
|---|---|---|
| `orchestrator_start` | Write | **`CIRCUIT start`** — checks connected accounts + SurrealDB + Redis + optional GitHub; gates on `AWAITING_ASSIGNMENTS`. |
| `orchestrator_assign` | Write | Assigns each connected account `mode='work'` (with job & deps) or `mode='idle'` to start the loop. |
| `orchestrator_tick` | Read/Claim | Returns next autonomous action (`STAY_IDLE`, `WAIT`, `EXECUTE_JOB`, `COMPLETE`, `HALTED_FAILED`, `MAX_ITERATIONS`). |
| `orchestrator_complete` | Write | Records redacted output, releases lease, unlocks downstream dependents, and finishes run when all work jobs complete. |

### 10. Read-Only GitHub CLI (`gh`) (5)

| Tool | Access | Purpose |
|---|---|---|
| `github_status` | Read | Verifies authoritative live branch HEAD ref + PR/CI summary via `gh` and optionally syncs to the Redis window. |
| `github_prs` | Read | Lists pull requests for the project's GitHub repository via read-only `gh`. |
| `github_ci_runs` | Read | Lists GitHub Actions workflow runs for the project's repository via read-only `gh`. |
| `github_ci_logs` | Read | Fetches redacted, truncated failed-step logs for a GitHub Actions run via `gh`. |
| `github_issues` | Read | Lists issues for the project's GitHub repository via read-only `gh`. |

### 11. Backups & Disaster Recovery (5)

| Tool | Access | Purpose |
|---|---|---|
| `backup_conversation` | Write | **`CIRCUIT backup`** — returns sanitized chat JSON for client-side Google Drive upload (`CIRCUIT-Backups/`). |
| `backup_create` | Admin | Creates an AES-256-GCM encrypted SurrealDB backup and uploads its manifest. |
| `backup_list` | Admin | Lists available encrypted SurrealDB backups and manifests from the backend. |
| `backup_verify_restore` | Admin | Downloads, verifies SHA-256, decrypts, and restores a backup into an isolated temp DB. |
| `backup_retention` | Admin | Evaluates or applies backup retention policy (never deletes the sole verified backup). |

### 12. Dedicated Cuprum MCP Bridge — Fail-Closed (16)

| Tool | Access | Purpose |
|---|---|---|
| `cuprum_list_clusters` | Read | List Cuprum clusters permitted by actor ACL (`list_clusters`). |
| `cuprum_list_nodes` | Read | List registered Cuprum cluster nodes with heartbeat status (`list_nodes`). |
| `cuprum_get_node_resources` | Read | Inspect node capability inventory and bounded telemetry (`node_id`). |
| `cuprum_get_cluster_capacity` | Read | Inspect allocatable nodes and OpenPBS scheduler capacity. |
| `cuprum_list_queues` | Read | List OpenPBS queues from the authoritative Cuprum scheduler. |
| `cuprum_list_jobs` | Read | List Cuprum jobs with optional client-side `state` filter. |
| `cuprum_get_job_status` | Read | Inspect normalized and raw OpenPBS status for a job (`pbs_job_id`). |
| `cuprum_get_job_allocation` | Read | Inspect scheduler-confirmed allocation and vnodes (`pbs_job_id`). |
| `cuprum_get_resource_utilization` | Read | Read bounded Cuprum resource utilization telemetry (`scope_id`). |
| `cuprum_search_engineering_tools` | Read | Search Cuprum engineering tool catalog metadata (cached under `cuprum:tool:*`). |
| `cuprum_get_execution_provenance` | Read | Inspect persisted OpenPBS, image digest, tool, and artifact hashes (`workload_id`). |
| `cuprum_request_service` | Write | Submit a governed service request to Cuprum Admin Panel (`POST /api/admin/requests`). |
| `cuprum_list_service_requests` | Read | Poll Cuprum Admin Panel service request statuses (`GET /api/admin/requests`). |
| `cuprum_submit_workload` | Write | Submit approval-gated workload (requires `approval_id`, `idempotency_key`, pinned `sha256:` digest; checks `cuprum:sim:<sha256>` cache first). |
| `cuprum_cancel_workload` | Write | Cancel an OpenPBS job (requires writer scope and explicit `approval_id`). |
| `cuprum_orchestrate_workflow` | Write | Execute a bounded DAG of Cuprum steps (parallel/sequential, `max_iterations`, `cuprum:agent:{run_id}:lease`, logs provenance to shared window). |

---

## 📦 Release Download & Verify

Download **`circuit-cuprum_v1.0.0.zip`** from [**Releases → circuit-cuprum_v1.0.0**](https://github.com/callmetechnophile/circuit/releases/tag/circuit-cuprum_v1.0.0):

| File | Link |
|---|---|
| **`circuit-cuprum_v1.0.0.zip`** | [Download ZIP](https://github.com/callmetechnophile/circuit/releases/download/circuit-cuprum_v1.0.0/circuit-cuprum_v1.0.0.zip) |
| **`SHA256SUMS.txt`** | [Download Checksums](https://github.com/callmetechnophile/circuit/releases/download/circuit-cuprum_v1.0.0/SHA256SUMS.txt) |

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
| Complete Install Guide (Any Device / Any Agent) | [install.md](https://github.com/callmetechnophile/circuit/blob/main/install.md) |
| Cuprum MCP Bridge Spec | [docs/cuprum-mcp-bridge-spec.md](https://github.com/callmetechnophile/circuit/blob/main/docs/cuprum-mcp-bridge-spec.md) |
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
