---
name: circuit
description: Connect web AI agents to local IDEs and engineering development environments through CIRCUIT.
---

# CIRCUIT — Connect Web Agents to Local IDEs

## A. Product Introduction

**CIRCUIT** (*A tool that connects web agents to local IDEs.*) is a connectivity and orchestration layer that enables cloud-based AI agents — such as ChatGPT Web, Claude Web, and Google Gemini — to securely interact with locally hosted development environments, engineering tools, and a persistent engineering context store via the **Model Context Protocol (MCP)**.

Instead of isolating context inside individual chat sessions, CIRCUIT bridges web agents and local IDEs (Antigravity, Claude Code, Cursor, VS Code) over shared, audited, project-scoped records backed by local persistent **SurrealDB**.

## B. Architecture

```text
Web AI Agents (ChatGPT / Claude / Gemini)
        │  HTTPS Streamable HTTP (/mcp) + OAuth 2.1 PKCE (or OpenAI Secure MCP Tunnel)
        ▼
Remote Relay / OAuth 2.1 /mcp-Only Facade (apps/api/oauth_gateway.py, 127.0.0.1:8050)
        │  Loopback HTTP forwarding (internal API/docs/UI return 404 publicly)
        ▼
CIRCUIT Local Bridge & FastAPI Server (apps/api/app.py, 127.0.0.1:8000)
        │  Shared 37-tool MCP Server (apps/mcp/server.py — Streamable HTTP & STDIO)
        ▼
Local Persistent SurrealDB 2.7.0 (rocksdb://, loopback-only 127.0.0.1:8010)
        ▲
Local IDEs (Antigravity / Claude Code / Cursor / VS Code via local STDIO MCP)
```

- **Web AI Agents:** Cloud reasoning interfaces connecting over remote HTTPS MCP.
- **MCP Protocol:** Standard JSON-RPC 2.0 transport (`2025-03-26` / `2025-11-25`).
- **Local MCP Server:** `apps/mcp/server.py` (`FastMCP`, 37 tools, shared across transports).
- **CIRCUIT Local Bridge:** `apps/api/app.py` enforcing Bearer auth, RBAC, rate limits (`429`), body limits (`413`), and audit logging.
- **Secure Remote Connectivity:** Outbound-established HTTPS tunnel + `apps/api/oauth_gateway.py` (PKCE `S256`, RFC 7591 DCR, RFC 9728 / RFC 8414 metadata), or OpenAI Secure MCP Tunnel for ChatGPT Web.
- **IDE Integration:** Local STDIO MCP configured via `install/install.ps1` or `install/install.sh`.
- **Engineering Context Storage:** Local persistent SurrealDB (`rocksdb://`, loopback `127.0.0.1:8010`) with AES-256-GCM encrypted backup support.

## C. Supported Workflows (When Bridge Is Connected)

1. **Discover local environments & projects:** `project_list`, `project_get`, `workspace_list`, `workspace_resolve`
2. **Inspect project context:** `context_get`, `context_history`, `context_publish`, `context_revise`
3. **Retrieve engineering decisions & specs:** `decision_list`, `decision_get`, `spec_get`, `spec_publish`
4. **Search project documentation & context:** `context_search` (BM25 full-text search)
5. **Create & track engineering handoffs:** `handoff_create`, `handoff_get`, `handoff_status`
6. **Record authorized development evidence:** `implementation_report`, `test_report`, `experiment_publish`, `git_commit_lookup`, `architecture_review`
7. **Verify connection health & provenance:** `audit_query`, `sync_status`, `conflict_list`, `conflict_resolve`
8. **One-word pairing & conversation backup:** `CIRCUIT connect` (`pair_conversation`), `CIRCUIT join cir_...` (`join_conversation`), `CIRCUIT disconnect` (`disconnect_conversation`), and `CIRCUIT backup` (`backup_conversation`: first verifies Google Drive is connected, creates folder `CIRCUIT-Backups` if missing, and saves `<YYYYMMDDTHHMMSSZ>_<compressed-chat-name>.json`)
9. **Persistent web-agent mesh & `chat_id` retrieval:**
   - `CIRCUIT connect web` (also recognize typo `CIRUIT connect web`) → call `connect_web`: connects the calling web agent to SurrealDB (`127.0.0.1:8010`), Redis hot context window (`127.0.0.1:6379`), and read-only GitHub (`gh` CLI branch HEAD verification), minting/reusing a persistent hash **`chat_<20 hex>`** stored until deleted. Return the `chat_id` and copyable `CIRCUIT retrieve <chat-id>` prompt so other web agents (ChatGPT / Claude / Gemini Web) attach to the exact same state.
   - `CIRCUIT retrieve <chat-id>` (or pasting a **bare `chat_...` hash**, or typo `CIRUIT retrieve <chat-id>`) → call `retrieve_chat`: restores that earlier chat from Redis/SurrealDB, attaches the calling agent, and returns `autonomous_directive`, `databases`, read-time `github_freshness`, `pinned`, `summary`, token-budgeted delta `turns`, and `token_metrics.savings_basis`. **Autonomous kickoff:** do NOT ask the user to repeat instructions—read `pinned.roles` and the latest `turns`, identify your role (`gemini-web`, `chatgpt-web`, `antigravity-local`, `claude-web`), immediately execute your stage if prerequisites are done, and append your results + `pinned_updates` back into the same `chat_id`.
   - `CIRCUIT delete <chat-id>` → call `delete_chat`: soft-deletes the chat (`status="DELETED"`) and purges its hot Redis keys. Unlike 5-minute ephemeral `cir_...` pairing codes, `chat_...` hashes never expire until explicitly deleted.
10. **General all-project autonomous orchestrator (`CIRCUIT start`):**
    - Call `orchestrator_start` on ANY project to discover all connected accounts, verify live **SurrealDB** (`127.0.0.1:8010`) + **Redis** (`127.0.0.1:6379`) + optional GitHub health, and return `ask_user_prompt`.
    - Ask the user to assign each account either **`work`** (job description, optional `depends_on`) or **`idle`**, then call `orchestrator_assign`.
    - Once running, each account checks `orchestrator_tick` (or receives the bare `chat_...` hash): `idle` stays parked (`STAY_IDLE`), blocked accounts wait (`WAIT`), ready accounts execute (`EXECUTE_JOB`) and report back via `orchestrator_complete` to unlock downstream accounts automatically until `COMPLETE`.

*(Admin-only SurrealDB backup tools — `backup_create`, `backup_list`, `backup_verify_restore`, `backup_retention` — require explicit admin credentials and are denied to non-admin agent tokens.)*

## D. Connection Workflow

### 1. Start the local CIRCUIT bridge (on the developer's workstation)
1. Start local persistent **SurrealDB** on `127.0.0.1:8010` (never expose publicly).
2. Start the CIRCUIT API & Streamable HTTP MCP server:
   `python -m apps.api.main` (listens on `127.0.0.1:8000`).
3. Start the minimal OAuth 2.1 `/mcp`-only gateway:
   `python -m apps.api.oauth_gateway --host 127.0.0.1 --port 8050 --upstream http://127.0.0.1:8000 --public-base-url https://<your-domain>`
4. Publish `127.0.0.1:8050` via an outbound HTTPS tunnel (e.g., named Cloudflare Tunnel).

### 2. Connect a Web AI Agent (Claude Web / Gemini / ChatGPT Web)
1. Configure a remote HTTPS Streamable HTTP connector pointing at `https://<your-domain>/mcp` with **OAuth**.
2. Approve via **Approve on This Computer (One Click)** on the consent page (or paste a scoped non-admin CIRCUIT API key on headless systems).
3. For local IDEs (Antigravity, Claude Code, Cursor, VS Code), run `install/install.ps1` (Windows) or `install/install.sh` (macOS/Linux).

### 3. Verify Connectivity
- Call `project_list` to confirm authenticated connectivity and project isolation.
- Call `audit_query` to confirm actor identity and origin (`http` vs `stdio`).
- Locally, run `python install/install.py check` to confirm `127.0.0.1:8010` and `127.0.0.1:8000` are reachable.

### 4. Troubleshooting
- **`401 Unauthorized`:** Missing, expired, or revoked Bearer/OAuth token. Re-authorize with an active scoped CIRCUIT API key.
- **`403 Forbidden` / MCP tool error:** Insufficient role (`READER` cannot mutate) or missing project membership.
- **`INVALID_TRANSITION`:** Attempted to modify or revert a `FROZEN` decision — use explicit `decision_supersede`.
- **Unreachable endpoint:** Verify your HTTPS tunnel, `oauth_gateway` (`127.0.0.1:8050`), and `apps.api.main` (`127.0.0.1:8000`) are running and `POST /mcp` returns `401` with `WWW-Authenticate: Bearer resource_metadata=...`.

## E. Security

- **Authenticated communication only:** All `/mcp` requests require valid OAuth 2.1 tokens or SHA-256-hashed Bearer API keys checked in constant time.
- **Database isolation:** Never expose SurrealDB publicly; preserve loopback binding at `127.0.0.1:8010`.
- **Minimal public surface:** Public HTTPS gateway exposes only `/health`, `/.well-known/*`, `/oauth/*`, and `/mcp` (`/api/v1/*`, `/docs`, `/connections` return `404`).
- **Least-privilege permissions:** Issue non-admin `READER` or `AGENT` keys scoped strictly to target `project_id`s.
- **Explicit approval & immutability:** Sensitive operations (superseding frozen decisions, credential revocation, backups) require explicit authorization. `FROZEN` decisions are immutable.
- **No secrets in plugins or Git:** Never place API keys, tokens, or `.env` files inside plugin archives, manifests, or chat prompts.

## Functional Limitations (Read Carefully)

Installing this plugin/skill **does NOT** by itself grant access to a developer's machine. This skill cannot:

- Execute shell commands on a developer's machine.
- Read local IDE files without an active, authenticated CIRCUIT bridge connection.
- Access a local MCP server (`localhost` / `127.0.0.1`) directly from a remote cloud agent.
- Modify GitHub repositories without an authorized GitHub integration.
- Query SurrealDB without a valid, running bridge connection and scoped credentials.

When no live bridge is connected, state clearly that remote MCP connectivity is not yet configured and guide the user through Section D above.

Repository: `https://github.com/callmetechnophile/circuit`
