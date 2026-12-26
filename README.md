<!-- CIRCUIT product identity -->
<p align="center">
  <img src="plugin/assets/circuit-logo.png" width="112" height="112" alt="CIRCUIT logo" />
</p>

<h1 align="center">CIRCUIT</h1>
<p align="center"><strong>A tool that connects web agents to local IDEs.</strong></p>
<p align="center">
  <a href="https://github.com/callmetechnophile/circuit/releases"><img src="https://img.shields.io/github/v/release/callmetechnophile/circuit" alt="Latest release"></a>
  <a href="https://github.com/callmetechnophile/circuit/actions/workflows/plugin-release.yml"><img src="https://img.shields.io/github/actions/workflow/status/callmetechnophile/circuit/plugin-release.yml?branch=main&label=plugin%20CI" alt="Plugin CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License"></a>
</p>

**CIRCUIT** is a connectivity and orchestration layer that connects cloud-based web agents to locally hosted IDEs, development environments, engineering tools, and persistent project context through the **Model Context Protocol (MCP)**.

It provides a shared MCP tool surface over local **STDIO** and **Streamable HTTP**, with secure remote-ingress options for supported web-agent clients. Project context, engineering decisions, specifications, handoffs, conflicts, implementation evidence, and audit records are persisted in a local-first **SurrealDB** store.

> **Important:** Installing the CIRCUIT skill/plugin does not, by itself, grant an agent access to a developer's machine. Remote IDE access requires a running local CIRCUIT service, an authenticated and reachable remote MCP endpoint, and a configured secure bridge/tunnel. Never expose the database or IDE ports directly to the internet.

**Repository:** [github.com/callmetechnophile/circuit](https://github.com/callmetechnophile/circuit)  
CIRCUIT was previously developed under **ECB / Engineering Context Bridge** and the repository name `circuits`. Historical paths and identifiers remain where needed for compatibility and traceability. See [the rebranding audit](docs/rebranding-audit.md).

---

## Contents
- [What CIRCUIT does](#what-circuit-does)
- [Architecture](#architecture)
- [Capabilities](#capabilities)
- [Platform compatibility](#platform-compatibility)
- [Installation](#installation)
- [Run locally](#run-locally)
- [Build the Perplexity plugin](#build-the-perplexity-plugin)
- [Releases](#releases)
- [Security](#security)
- [Development and validation](#development-and-validation)
- [Documentation](#documentation)

## What CIRCUIT does

CIRCUIT bridges two environments:

- **Web agents:** cloud-hosted assistants that need access to approved engineering context and tools.
- **Local development environments:** IDEs, repositories, local services, and engineering workflows that remain under the developer's control.

A common MCP interface lets supported clients discover tools and invoke authorized operations without each client needing a separate implementation of the underlying engineering-context logic.

Typical workflows include:
- Discover projects and workspaces.
- Search and retrieve engineering context.
- Read frozen decisions and specifications.
- Create and track implementation handoffs.
- Inspect conflicts and synchronization status.
- Record implementation, experiment, and test evidence.
- Review audit history and provenance.

Actual tool availability depends on the installed server version, authentication, role, and project-level authorization.

## Architecture

```mermaid
flowchart TB
  subgraph Agents["Web agents and local agent clients"]
    CHATGPT["ChatGPT Web"]
    CLAUDE["Claude Web"]
    PERPLEXITY["Perplexity Computer"]
    GEMINI["Gemini Enterprise / supported Gemini surface"]
    IDE["Antigravity and local MCP clients"]
  end
  subgraph Ingress["Client-specific ingress"]
    OAI["OpenAI Secure MCP Tunnel"]
    HTTPS["HTTPS tunnel / reverse proxy + OAuth gateway"]
    STDIO["Local STDIO"]
  end
  subgraph Core["CIRCUIT local runtime"]
    MCP["Shared MCP server and tools"]
    API["FastAPI service and /mcp endpoint"]
    UI["Local connections UI"]
  end
  DB[("Local SurrealDB")]
  CHATGPT --> OAI --> MCP
  CLAUDE --> HTTPS
  PERPLEXITY --> HTTPS
  GEMINI --> HTTPS
  HTTPS --> API --> MCP
  IDE --> STDIO --> MCP
  UI --> API
  MCP --> DB
```

### Components and local endpoints

| Component | Responsibility | Default address |
|---|---|---|
| MCP server | Shared tool interface over supported transports | STDIO / HTTP |
| CIRCUIT API | Application runtime and Streamable HTTP MCP endpoint | `127.0.0.1:8000` |
| OAuth gateway | Authenticated, restricted remote MCP ingress | `127.0.0.1:8050` |
| SurrealDB | Local persistent engineering context | `127.0.0.1:8010` |
| Connections UI | Local client configuration and connection information | `http://127.0.0.1:8000/connections` |

Core implementation includes Python 3.11+, FastAPI, Uvicorn, the MCP Python SDK / FastMCP, SurrealDB 2.x, local STDIO, Streamable HTTP, OAuth gateway functionality, and OpenAI Secure MCP Tunnel integration. Verify actual deployment configuration before relying on defaults.

## Capabilities

| Domain | Example operations |
|---|---|
| Projects and workspaces | `project_list`, project lookup, workspace discovery and resolution |
| Engineering context | `context_search`, context retrieval, history, publication and revision |
| Decisions and specifications | Decision listing/retrieval, specification retrieval and publication |
| Handoffs | Handoff creation, retrieval and status |
| Conflicts and synchronization | Conflict listing/resolution and synchronization status |
| Engineering evidence | Implementation reports, test reports, experiments and architecture reviews |
| Audit and provenance | Audit queries and Git commit lookup |
| Backup | Administrative backup, verification, restore and retention operations where enabled |

Mutating operations require appropriate permissions. Frozen decisions are protected by lifecycle validation; invalid state transitions are rejected rather than silently changing a decision.

## Platform compatibility

Compatibility is tracked per product surface. A configured or initialized connection is not equivalent to end-to-end tool execution or local IDE access.

| Client / surface | Integration | Evidence status |
|---|---|---|
| Antigravity (local) | Local STDIO MCP | **Functionally verified** in project compatibility records |
| ChatGPT Web | OpenAI Secure MCP Tunnel | **Functionally verified** in M7 live validation |
| Claude Web | Remote Streamable HTTP + OAuth 2.1 | **Functionally verified** in project compatibility records |
| Generic MCP HTTP client | Streamable HTTP + configured authentication | **Functionally verified** in local validation |
| Gemini Enterprise / Team | Remote Streamable HTTP + Google-supported auth | **Connection verified**; consult current matrix for tool-call evidence |
| Perplexity Computer | Plugin/skill package plus separately configured remote MCP connector | **Package/configuration available; live connection must be validated per deployment** |
| Gemini consumer web | Custom remote MCP connector | **Unsupported** in current compatibility record |
| Meta Muse | Remote MCP configuration | **Configuration generated; live connection not verified** |

See the [M8 platform compatibility matrix](ecb/m8-platform-compatibility-matrix.md) for evidence, product-surface distinctions, and restrictions. Do not infer support for a consumer product from an enterprise variant.

## Installation

### Local IDE clients

Clone the repository and install dependencies. Run the dry-run first; inspect the proposed changes before modifying IDE configuration.

**Windows (PowerShell):**
```powershell
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
.\install\install.ps1 install -DryRun
.\install\install.ps1 install -Clients "antigravity,claude-code,cursor,vscode"
```

**macOS / Linux:**
```bash
git clone https://github.com/callmetechnophile/circuit.git
cd circuit
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
sh install/install.sh install --dry-run
sh install/install.sh install --clients antigravity,claude-code,cursor,vscode
```

The installer is intended to back up existing MCP configuration and preserve unrelated server entries. Review its output and client-specific instructions in [integrations](integrations/) and the [installation guide](docs/installation/README.md).

### Perplexity Computer

1. Build or download the versioned plugin ZIP (see [Build the Perplexity plugin](#build-the-perplexity-plugin) and [Releases](#releases)).
2. In Perplexity Computer, open **Plugins → Add custom → Upload plugin or skill**.
3. Upload the ZIP.
4. For live tools, separately configure a supported remote MCP connector using a deployed HTTPS endpoint and the authentication flow supported by Perplexity.

Uploading the skill/plugin installs agent-side instructions and metadata. It does **not** connect to a local IDE, local STDIO server, or SurrealDB by itself.

### Gemini and other remote MCP clients

Remote clients need a publicly reachable HTTPS MCP endpoint, deployed behind secure ingress/tunnel and authenticated according to the target client's supported flow. A GitHub repository URL is not an MCP endpoint.

```text
https://<your-circuit-domain>/mcp
```

This is a deployment template, not a live endpoint. Replace it only with a domain you control and have configured. Check the platform compatibility matrix before attempting consumer or enterprise integrations.

## Run locally

1. Install Python 3.11+ and project dependencies.
2. Start SurrealDB using [the setup guide](docs/setup.md), bound to `127.0.0.1:8010`.
3. Configure database URL and credentials using the documented local environment configuration. Do not commit secrets.
4. Start the CIRCUIT API and MCP server:

```bash
python -m apps.api.main
```

5. If enabled, open the local connections UI at `http://127.0.0.1:8000/connections`.
6. Configure a local IDE using the installer or a client-specific template.

For remote access, follow the [installation guide](docs/installation/README.md), [security documentation](docs/security.md), and [tunnel runbook](deployment/tunnel/README.md). Never expose SurrealDB directly.

## Build the Perplexity plugin

The plugin source package is in `plugin/`. The packaging script validates plugin metadata, skill frontmatter, required icon assets, marketplace metadata, optional remote MCP configuration, secret patterns, archive structure, and size limits.

```bash
python scripts/package_plugin.py --validate-only
python scripts/package_plugin.py --out-dir dist
```

Expected output:

```text
dist/
├── circuit-perplexity-plugin-v0.1.0.zip
└── SHA256SUMS.txt
```

The ZIP places plugin files at its root, including `plugin.json`, the CIRCUIT skill, documentation, and logo assets. The package intentionally does not declare a fake or placeholder remote MCP URL. Configure the remote connector separately when a real HTTPS endpoint is deployed.

Verify the checksum:

**Linux / macOS**
```bash
cd dist
sha256sum -c SHA256SUMS.txt
```

**Windows PowerShell**
```powershell
Get-FileHash .\dist\circuit-perplexity-plugin-v0.1.0.zip -Algorithm SHA256
Get-Content .\dist\SHA256SUMS.txt
```

See [Perplexity installation](docs/perplexity-installation.md) for upload and remote-connector setup.

## Releases

GitHub Releases are the canonical distribution location for versioned plugin archives. The [plugin release workflow](.github/workflows/plugin-release.yml) is configured to validate manifests, run lint/type-check/tests, build the reproducible ZIP, generate SHA-256 checksums, and attach the ZIP and checksum to a GitHub Release when a version tag is pushed.

- **GitHub Releases:** https://github.com/callmetechnophile/circuit/releases
- **Latest release ZIP:** published as a versioned asset after a release is created. Do not assume a download URL is live before verifying the release.

A GitHub Actions workflow artifact is temporary CI output, not a published GitHub Release asset. Until a tagged release is published, build the archive locally using the commands above or download the artifact from a successful Actions run.

Use semantic version tags (for example, `v0.1.0`). Do not commit generated ZIPs, credentials, or local runtime data into the source tree.

## Security

- Keep SurrealDB bound to loopback; do not expose database ports publicly.
- Do not expose IDE/debug ports directly to the internet.
- Use TLS for remote ingress and the authentication mechanism supported by the target client.
- Use scoped, least-privilege credentials and project authorization.
- Keep API keys, OAuth secrets, private keys, and local `.env` files out of Git and plugin archives.
- Back up client configuration before installer changes and inspect generated diffs.
- Audit state-changing operations and use explicit authorization for sensitive actions.
- Preserve frozen-decision immutability and use explicit supersession workflows where supported.
- Revoke credentials and remote access when no longer required.

See [Security](docs/security.md), [Operations](docs/operations.md), and [Backup & Recovery](docs/backup-and-recovery.md).

## Development and validation

```bash
python -m pip install -e ".[dev]"
pytest -v
ruff check ecb adapters apps contracts scripts tests install
mypy ecb adapters apps contracts scripts
python scripts/package_plugin.py --validate-only
python scripts/package_plugin.py --out-dir dist
```

Some integration tests require a running local SurrealDB instance and explicit test configuration. A test not run must not be reported as passing. See [the GitHub Actions workflow](.github/workflows/plugin-release.yml) for the automated checks applied to plugin builds and tagged releases.

## Documentation

**Architecture and operations**
- [Architecture](docs/architecture.md)
- [MCP server and API](docs/mcp-and-api.md)
- [Data model](docs/data-model.md)
- [Setup](docs/setup.md)
- [Operations](docs/operations.md)
- [Security](docs/security.md)
- [Backup and recovery](docs/backup-and-recovery.md)

**Installation and integrations**
- [Installation guide](docs/installation/README.md)
- [Installation architecture audit](docs/installation/architecture-audit.md)
- [Perplexity Computer installation](docs/perplexity-installation.md)
- [Plugin source and manifest](plugin/)
- [Antigravity](integrations/antigravity/)
- [Claude](integrations/claude/)
- [Cursor](integrations/cursor/)
- [VS Code](integrations/vscode/)
- [Generic MCP](integrations/generic-mcp/)

**Engineering records**
- [Rebranding and legacy identifier audit](docs/rebranding-audit.md)
- [M7 live acceptance report](ecb/m7-live-acceptance-report.md)
- [M7 operations runbook](ecb/m7-operations-runbook.md)
- [M8 universal MCP specification](ecb/m8-universal-mcp-spec.md)
- [M8 endpoint generation guide](ecb/m8-endpoint-generation-guide.md)
- [M8 implementation report](ecb/m8-implementation-report.md)
- [M8 platform compatibility matrix](ecb/m8-platform-compatibility-matrix.md)
- [Historical engineering records](ecb/)

## Project status

CIRCUIT is under active development. The repository contains a local MCP implementation, client configuration/install tooling, persistent engineering-context storage, a Perplexity plugin package definition, and a reproducible packaging/release workflow, alongside recorded validation for selected client surfaces.

The compatibility matrix is the source of truth for platform verification. Remote client availability, OAuth callbacks, product-tier restrictions, and local-bridge reachability vary by platform and deployment. A generated configuration or successful connection handshake is not equivalent to end-to-end functional verification.

Contributions should preserve project history, security boundaries, and frozen engineering decisions.
