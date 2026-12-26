<p align="center">
  <img src="https://raw.githubusercontent.com/callmetechnophile/circuit/main/plugin/assets/circuit-logo.png" width="112" height="112" alt="CIRCUIT logo" />
</p>

<h1 align="center">CIRCUIT</h1>

<p align="center">
  <strong>Connect web AI agents to local IDEs — over MCP.</strong>
</p>

<p align="center">
  <a href="https://github.com/callmetechnophile/circuit/releases/tag/v1.0.0"><img src="https://img.shields.io/github/v/release/callmetechnophile/circuit?style=for-the-badge&color=0ea5e9" alt="Release v1.0.0"></a>
  <a href="https://github.com/callmetechnophile/circuit/actions/workflows/plugin-release.yml"><img src="https://img.shields.io/github/actions/workflow/status/callmetechnophile/circuit/plugin-release.yml?branch=main&style=for-the-badge&label=CI" alt="CI Status"></a>
  <img src="https://img.shields.io/badge/MCP-53%20tools-6366f1?style=for-the-badge" alt="53 MCP Tools">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/SurrealDB-2.x-ff00a0?style=for-the-badge" alt="SurrealDB 2.x">
  <a href="https://pypi.org/project/cxrcxxt-mcp/"><img src="https://img.shields.io/pypi/v/cxrcxxt-mcp?style=for-the-badge&color=3775a9&logo=pypi&logoColor=white" alt="PyPI cxrcxxt-mcp"></a>
  <a href="https://github.com/callmetechnophile/circuit/blob/main/plugin/LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge" alt="MIT License"></a>
</p>

<p align="center">
  <a href="https://github.com/callmetechnophile/circuit/releases/download/v1.0.0/circuit-v1.0.0.zip"><img src="https://img.shields.io/badge/Download-circuit--v1.0.0.zip-f97316?style=for-the-badge&logo=github" alt="Download circuit-v1.0.0.zip"></a>
  <a href="#-quick-install"><img src="https://img.shields.io/badge/Quick%20Install-Windows%20%7C%20Linux-111827?style=for-the-badge" alt="Quick Install"></a>
  <a href="#-one-word-commands"><img src="https://img.shields.io/badge/Workflow-One--Word%20Commands-111827?style=for-the-badge" alt="One-Word Commands"></a>
</p>

---

## 🏗️ How It Works

```mermaid
flowchart LR
    subgraph Web["☁️ Web Agents"]
        CG["ChatGPT Web"]
        CL["Claude Web"]
        GM["Gemini Enterprise"]
    end

    subgraph Edge["🔒 Secure Ingress"]
        OAI["OpenAI MCP Tunnel"]
        GW["OAuth 2.1 Gateway\n127.0.0.1:8050"]
    end

    subgraph Local["💻 Your Machine (Loopback Only)"]
        API["CIRCUIT API /mcp\n127.0.0.1:8000"]
        MCP["Shared MCP Core\n53 Tools"]
        DB[("SurrealDB\n127.0.0.1:8010")]
    end

    subgraph IDE["🧑‍💻 Local IDEs"]
        AG["Antigravity / Cursor\nVS Code / Claude Code"]
    end

    CG --> OAI --> API
    CL --> GW --> API
    GM --> GW
    API --> MCP
    AG <-->|"STDIO"| MCP
    MCP <--> DB
```

| Layer | Role | Default Bind |
|---|---|---|
| **CIRCUIT API** | FastAPI + Streamable HTTP `/mcp` + UI | `127.0.0.1:8000` |
| **OAuth Gateway** | Public HTTPS `/mcp` facade (PKCE + DCR) | `127.0.0.1:8050` |
| **SurrealDB** | Local persistent store (never exposed) | `127.0.0.1:8010` |
| **Connections UI** | One-click OAuth approval & setup | `http://127.0.0.1:8000/connections` |

---

## ⚡ Quick Install

### Prerequisites

![Python](https://img.shields.io/badge/Python-3.11%2B-blue?style=flat-square)
![Git](https://img.shields.io/badge/Git-2.x-f05032?style=flat-square)
![SurrealDB](https://img.shields.io/badge/SurrealDB-2.x%20(local)-ff00a0?style=flat-square)

```bash
# Install directly from GitHub (CLI: circuit-api, circuit-mcp, circuit-oauth-gateway, circuit-install)
pip install "git+https://github.com/callmetechnophile/circuit.git"

# PyPI package (`cxrcxxt-mcp`)
pip install cxrcxxt-mcp
```

---

### 🪟 Windows (PowerShell)

```powershell
# 1. Clone & install
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"

# 2. Preview IDE config changes (creates backups, preserves existing servers)
.\install\install.ps1 -Action install -DryRun

# 3. Configure your local IDEs
.\install\install.ps1 -Action install -Clients "antigravity,claude-code,cursor,vscode"

# 4. Start SurrealDB on 127.0.0.1:8010 (see docs/setup.md), then launch CIRCUIT
python -m apps.api.main
```

---

### 🐧 Linux / macOS (Bash)

```bash
# 1. Clone & install
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"

# 2. Preview IDE config changes (creates backups, preserves existing servers)
sh install/install.sh install --dry-run

# 3. Configure your local IDEs
sh install/install.sh install --clients antigravity,claude-code,cursor,vscode

# 4. Start SurrealDB on 127.0.0.1:8010 (see docs/setup.md), then launch CIRCUIT
python -m apps.api.main
```

<p align="center">
  <em>Open <code>http://127.0.0.1:8000/connections</code> to approve web agents in one click.</em>
</p>

> [!TIP]
> Check install health anytime: `python install/install.py check`  
> Remove safely (restores config without touching other MCP servers): `python install/install.py uninstall`

---

## 🔗 One-Word Commands

```mermaid
sequenceDiagram
    actor User
    participant A as Web Agent or IDE
    participant DB as Local SurrealDB
    participant B as Other Side

    User->>A: CIRCUIT connect
    A->>DB: pair_conversation (SHA-256 hash, 5-min TTL)
    A-->>User: CIRCUIT join cir_...

    User->>B: CIRCUIT join cir_...
    B->>DB: join_conversation (verify & scrub hash)
    B-->>User: Connected — pairing successful
    A-->>User: Connected — pairing successful

    User->>A: CIRCUIT backup
    A->>DB: backup_conversation (sanitized JSON)
    A-->>B: Upload to Google Drive CIRCUIT-Backups/

    User->>A: CIRCUIT disconnect
    A->>DB: Close both sessions & delete state
```

| Command | Action |
|---|---|
| `CIRCUIT connect` | Generates a 5-min `cir_...` pairing code (`pair_hash` scrubbed on join) |
| `CIRCUIT join cir_...` | Auto-links both sessions and confirms on both sides |
| `CIRCUIT disconnect` | Closes both linked sessions immediately |
| `CIRCUIT backup` | Exports sanitized chat JSON to Google Drive **`CIRCUIT-Backups/`** (`<timestamp>_<chat>.json`) |

---

## 🌐 Platform Matrix

| Platform | Transport | Status |
|---|---|---|
| **Antigravity** | Local `STDIO` | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **ChatGPT Web** | OpenAI Secure MCP Tunnel | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Claude Web** | Streamable HTTP + OAuth 2.1 | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Gemini Enterprise** | Streamable HTTP + One-Click OAuth | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Generic MCP HTTP** | Streamable HTTP + Bearer | ![Verified](https://img.shields.io/badge/Verified-22c55e?style=flat-square) |
| **Meta Muse** | Remote MCP config | ![Generated](https://img.shields.io/badge/Config%20Ready-f59e0b?style=flat-square) |
| **Gemini Consumer** | Streamable HTTP + OAuth 2.1 (Connected Apps) | ![Supported](https://img.shields.io/badge/Supported-0ea5e9?style=flat-square) |

---

## 🧩 Capabilities (53 MCP Tools)

```mermaid
flowchart TD
    C["CIRCUIT MCP Surface (53 Tools)"]
    C --> P["Projects & Workspaces (7)"]
    C --> X["Context, Specs & Decisions (14)"]
    C --> T["Continuous Tunnel & Pairing (15)"]
    C --> E["Handoffs, Reports & Audit (9)"]
    C --> B["Encrypted DB & Chat Backups (5)"]
    C --> S["Conflicts & Provenance (3)"]
```

---

## 📦 Release Download & Verify

Download **`circuit-v1.0.0.zip`** from [**Releases → v1.0.0**](https://github.com/callmetechnophile/circuit/releases/tag/v1.0.0):

| File | Link |
|---|---|
| **`circuit-v1.0.0.zip`** | [Download ZIP](https://github.com/callmetechnophile/circuit/releases/download/v1.0.0/circuit-v1.0.0.zip) |
| **`SHA256SUMS.txt`** | [Download Checksums](https://github.com/callmetechnophile/circuit/releases/download/v1.0.0/SHA256SUMS.txt) |

**Verify checksum:**
```bash
# Linux / macOS
sha256sum -c SHA256SUMS.txt
```
```powershell
# Windows PowerShell
Get-FileHash .\circuit-v1.0.0.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

**Build from source:**
```bash
python scripts/package_plugin.py --out-dir dist
```

---

## 🛡️ Security at a Glance

```mermaid
flowchart LR
    PUB["Public HTTPS\n/mcp · /oauth/* · /.well-known/* · /health"]
    BLK["Blocked (404)\n/api/v1/* · /docs · /connections"]
    DB["Loopback Only\nSurrealDB 127.0.0.1:8010"]

    PUB --> GW["Auth + RBAC + Rate Limits"]
    GW --> DB
```

- ✅ SurrealDB & IDE ports **never** exposed to the internet
- ✅ OAuth 2.1 PKCE + SHA-256 Bearer keys, project isolation, audit trail
- ✅ Frozen decisions are immutable (explicit supersession only)
- ✅ Secrets & pairing hashes never stored in Git, logs, or plugin ZIPs

> **Note:** Installing the plugin archive alone does not grant local machine access — your local CIRCUIT runtime and tunnel must be running.

---

## 🛠️ Development Checks

```bash
ruff check ecb adapters apps contracts scripts tests install
mypy ecb adapters apps contracts scripts
pytest tests/unit -v
python scripts/package_plugin.py --validate-only
```

---

## 📚 Docs

| Guide | Link |
|---|---|
| Setup & SurrealDB | [docs/setup.md](docs/setup.md) |
| Installation Guide | [docs/installation/README.md](docs/installation/README.md) |
| MCP Tools & API | [docs/mcp-and-api.md](docs/mcp-and-api.md) |
| Continuous Tunnel V0.1 | [docs/continuous-tunnel-v0.1-spec.md](docs/continuous-tunnel-v0.1-spec.md) |
| Backup & Recovery | [docs/backup-and-recovery.md](docs/backup-and-recovery.md) |
| Security & Operations | [docs/security.md](docs/security.md) · [docs/operations.md](docs/operations.md) |
| Client Integrations | [Antigravity](integrations/antigravity/) · [Claude](integrations/claude/) · [Cursor](integrations/cursor/) · [VS Code](integrations/vscode/) · [Gemini](integrations/gemini/) |
| Compatibility Matrix | [ecb/m8-platform-compatibility-matrix.md](ecb/m8-platform-compatibility-matrix.md) |

---

<p align="center">
  <sub>Previously developed as <strong>ECB / Engineering Context Bridge</strong> (<code>circuits</code>) — see <a href="docs/rebranding-audit.md">rebranding audit</a>.</sub>
</p>
