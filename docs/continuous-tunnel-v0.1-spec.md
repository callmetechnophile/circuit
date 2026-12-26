# CIRCUIT Continuous Bidirectional IDE ↔ Web Agent Tunnel — V0.1 Specification

**Status:** Implementing on `feature/continuous-tunnel-v0.1`  
**Project:** `CIRCUIT` (`de3699f8-0035-4eaa-ac1c-09a1fbf5c6d7`)  
**Handoff:** `fbf12045-984e-435b-9f87-e4d09b5e36fe`  
**Frozen Constraint Preserved:** `ADR-M7-LIVE-1` — SurrealDB remains private on `127.0.0.1:8010`

---

## 1. Repository Audit Summary

| Area | Existing Baseline | V0.1 Finding |
|---|---|---|
| **Local IDE transport** | `apps/mcp/main.py` (`--transport stdio`) | Works offline against persistent SurrealDB; keeps `client_id` from `ECB_LOCAL_CLIENT_ID`. |
| **Remote HTTP transport** | `apps/api/app.py` (`FastMCP`, `mcp==1.30.0`, `/mcp`) | `stateless_http=True` by default for proxy/tunnel reliability (ChatGPT Web, Claude Web, Gemini). Preserved as default; `ECB_MCP_STATELESS_HTTP=false` opts into stateful SDK sessions. |
| **Database** | SurrealDB 2.7.0 (`rocksdb://`, `127.0.0.1:8010`) | 16 existing tables (`SCHEMALESS`), multi-statement `BEGIN TRANSACTION; ... COMMIT TRANSACTION;` atomic blocks. |
| **Existing MCP surface** | 37 tools (`apps/mcp/server.py`) | Fully preserved; V0.1 adds 12 tunnel tools (49 total). |
| **Auth / Policy** | `ECBAuthAndLoggingMiddleware`, `CallerContext`, `ecb/policies/engine.py` | Reused for project isolation, RBAC, rate limiting (`429`), and body limits (`413`). |
| **Workspace** | `workspace_list` returned `[]` for project `de3699f8-0035-4eaa-ac1c-09a1fbf5c6d7` | Noted; not mutated implicitly during audit. |
| **Frozen decision** | `ADR-M7-LIVE-1` (`FROZEN`, rev 4) | Preserved untouched. |

---

## 2. Architecture

```mermaid
flowchart LR
    subgraph Web["Web AI Agents"]
        CG["ChatGPT Web\n(OpenAI Secure MCP Tunnel)"]
        CL["Claude Web / Gemini\n(OAuth 2.1 HTTPS Gateway)"]
    end

    subgraph Runtime["CIRCUIT Local Runtime (127.0.0.1)"]
        API["FastAPI + /mcp (49 tools)\n+ /api/v1/.../tunnel/stream (SSE)"]
        TS["TunnelService (ecb/tunnel/)\nSessions · Queue · Ack · Wait · Resume"]
        DB[("SurrealDB 2.7.0\n127.0.0.1:8010\ntunnel_* tables")]
    end

    subgraph Local["Local IDE"]
        AG["Antigravity / IDE Agent\n(STDIO MCP)"]
    end

    CG --> API
    CL --> API
    AG --> TS
    API --> TS
    TS --> DB
```

---

## 3. Transport Evaluation & Strategy

| Mechanism | Pinned SDK / Client Support | V0.1 Role |
|---|---|---|
| **Stateful MCP Streamable HTTP** | Supported via `ECB_MCP_STATELESS_HTTP=false` in `FastMCP` (`mcp==1.30.0`) | Optional opt-in; **default stays `stateless_http=True`** so proxies/tunnels and server restarts never orphan `Mcp-Session-Id` handles. All session state lives durably in SurrealDB instead. |
| **SSE Notifications (`text/event-stream`)** | Supported on FastAPI (`GET /api/v1/projects/{id}/tunnel/stream`) with `Last-Event-ID` resume cursor & heartbeats | Push channel for local/compatible HTTP clients; never assumed for ChatGPT Web or STDIO. |
| **Bounded Long-Polling (`message_wait`)** | Universal across **all** MCP clients (ChatGPT Web, Claude, Gemini, Antigravity STDIO) | **Primary interoperable delivery tool.** Clamped `[0, 30]s`, wakes immediately on in-process event signal or polls SurrealDB every `200ms` across separate processes (accepted V0.1 tradeoff for cross-process STDIO ↔ HTTP simplicity; avoids requiring a separate IPC broker). |
| **Raw WebSocket** | Not universally supported by target web MCP clients | **Intentionally omitted.** |

---

## 4. Session Lifecycle

```mermaid
stateDiagram-v2
    [*] --> ACTIVE: create_session
    ACTIVE --> ACTIVE: heartbeat
    ACTIVE --> DISCONNECTED: heartbeat timeout
    DISCONNECTED --> ACTIVE: resume_session
    ACTIVE --> EXPIRED: expires_at reached
    DISCONNECTED --> EXPIRED: expires_at reached
    ACTIVE --> CLOSED: close_session
    DISCONNECTED --> CLOSED: close_session
```

Fields: `session_id`, `project_id`, `client_id`, `client_type`, `transport`, `session_status`, `created_at`, `last_seen`, `expires_at`, `last_acknowledged_sequence`, `metadata`, `closed_reason`.

---

## 4.1 Symmetric One-Hash Conversation Pairing

Either peer (**Web → IDE** or **IDE → Web**) may initiate pairing:
1. Initiator writes **`CIRCUIT connect`** → calls `pair_conversation(project_id?, conversation_title, client_type, transport)` → stores SHA-256 `pair_hash` with a **strict 5-minute TTL (`pair_expires_at`, 300s)** in `tunnel_sessions` (never plaintext) and returns `cir_<20 hex>` + `paste_prompt: "CIRCUIT join cir_..."`. Rejected with `ConflictError` if the caller already has an active linked session in that project.
2. Responder pastes **`CIRCUIT join cir_...`** → calls `join_conversation(pair_code, client_type, transport)` → verifies hash & 5-minute TTL (scrubs expired hash immediately), rejects if either side is already connected or the pairing code was already used, cross-links `peer_session_id` / `peer_client_id`, clears `pair_hash` and `pair_expires_at` on **both** sessions immediately upon pairing (while keeping `peer_session_id` to block duplicate pairing), emits `peer_joined`, and returns pending messages.
3. Either side writes **`CIRCUIT disconnect`** → calls `disconnect_conversation()` → closes **both** linked sessions, emits `peer_disconnected`, and permanently deletes `pair_hash` / `pair_expires_at` (`NONE`) from SurrealDB so the old hash can never be reused.

## 5. Message Envelope & Delivery Semantics

**Delivery Guarantee:** **At-least-once delivery** with **idempotent acknowledgements** and **recipient-side deduplication** (`seen_message_ids` + unique `idempotency_key` on send). **Exactly-once delivery is NOT claimed.**

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> QUEUED: atomic persist + seq assign
    QUEUED --> DELIVERED: receive / wait / resume / SSE
    DELIVERED --> ACKNOWLEDGED: idempotent message_acknowledge
    DELIVERED --> RETRYING: retry scheduled
    RETRYING --> DELIVERED: re-delivery
    RETRYING --> FAILED: max_retries exceeded
    QUEUED --> EXPIRED: expires_at passed
    DELIVERED --> EXPIRED: expires_at passed
    RETRYING --> EXPIRED: expires_at passed
```

- **Sequence allocation:** Atomic per-`project_id` counter (`tunnel_counters:<project_id>`) updated inside `BEGIN TRANSACTION; ... COMMIT TRANSACTION;` with retry on optimistic RocksDB write conflict, backed by unique index `uq_tunnel_msg_project_seq (project_id, sequence_number)`.
- **Producer idempotency:** Unique index `uq_tunnel_msg_idempotency (project_id, sender_id, idempotency_key)`. Duplicate sends return the existing message (`duplicate: true`) with zero extra sequence increment.
- **Consumer idempotency:** `tunnel_acknowledgements` uses deterministic record ID `<message_id>:<client_id>` and unique index `uq_tunnel_ack_msg_client`. Repeated ACKs return the existing ACK without mutating timestamps or regressing `last_acknowledged_sequence`.
- **Resume / receive interaction:** `resume_session` internally calls `message_resume`, transitioning recovered pending messages from `QUEUED` → `DELIVERED`. Consequently, an immediate follow-up `message_receive(include_delivered=False)` returns `count: 0`; pass `include_delivered=True` (or re-call `message_resume`) to inspect unacknowledged `DELIVERED` messages. Acknowledged messages (`ACKNOWLEDGED`) are never re-delivered.
- **Route project scoping:** All `/api/v1/projects/{project_id}/tunnel/*` session and message handlers verify both caller authorization AND that the loaded record's `project_id` matches the URL `{project_id}` (returning `404` on cross-project mismatch even for multi-project callers).

---

## 6. Operational Limits, Retention & Failure Modes

| Setting (`ECB_*`) | Default | Purpose |
|---|---|---|
| `ECB_TUNNEL_SESSION_TTL_SECONDS` | `3600` | Session expiry window (extended on `heartbeat` / `resume_session`) |
| `ECB_TUNNEL_HEARTBEAT_TIMEOUT_SECONDS` | `120` | Liveness timeout marking `ACTIVE` sessions `DISCONNECTED` |
| `ECB_TUNNEL_MESSAGE_TTL_SECONDS` | `86400` | Default message expiry |
| `ECB_TUNNEL_MAX_PAYLOAD_BYTES` | `65536` | Max serialized JSON payload size per message |
| `ECB_TUNNEL_MAX_RETRIES` | `5` | Max delivery attempts before `FAILED` |
| `ECB_TUNNEL_MAX_WAIT_SECONDS` | `30` | Upper bound for `message_wait` long-poll |
| `ECB_TUNNEL_MAX_QUEUE_DEPTH` | `1000` | Max pending (`QUEUED`/`DELIVERED`/`RETRYING`) messages per project before backpressure (`ConflictError` / `409`) |

**Security & Privacy:**
- Every operation verifies `CallerContext`, project membership (`PROJECT_ISOLATION`), and role (`READER` cannot send/receive/ack/close/create sessions).
- Callers can only manage/receive/ack their own `client_id` resources unless `is_admin=True`.
- Logs emit correlation IDs, `project_id`, `session_id`, `message_id`, `sequence_number`, `delivery_status`, and latency — **never** message payloads or credentials.
- SurrealDB stays strictly on `127.0.0.1:8010`.

**Failure Modes:**
- **Process crash / restart:** All sessions, messages, sequences, delivery attempts, and ACKs persist in RocksDB; reconnecting clients resume cleanly from `last_acknowledged_sequence`.
- **Concurrent writers:** SurrealQL atomic counter transactions + bounded conflict retry prevent duplicate/corrupted sequences.
- **Slow/offline recipient:** Messages buffer in SurrealDB until `expires_at` or `tunnel_max_queue_depth` backpressure triggers.
