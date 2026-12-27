# CIRCUIT — `connect web` & Persistent `chat_id` Retrieval Spec (V0.1)

**Status:** DRAFT (awaiting user approval before implementation)  
**Branch:** `feature/shared-context-window-v0.1`  
**Base commit:** `20b1d31`  
**Frozen decisions respected:** `ADR-M7-LIVE-1` (SurrealDB loopback `127.0.0.1:8010`), Redis loopback `127.0.0.1:6379`, read-only allowlisted `gh` CLI.

## 1. Goal

Add two simple, web-agent-friendly commands backed by a persistent hash `chat_id`:

1. **`CIRCUIT connect web`** (MCP tool: `connect_web`)
   - Connects the calling web agent to the project's shared **SurrealDB**, **Redis** hot context window, and **GitHub** (`gh` CLI read-only branch ref lookup).
   - Registers/heartbeats the calling agent in the multi-agent awareness layer.
   - Generates a **persistent hash `chat_id`** (`chat_<20 lowercase hex>`) on the **initial** connection to SurrealDB—or **reuses** the existing non-deleted `chat_id` for the project unless `new_chat=True`.
   - Returns the shared `chat_id`, live DB/Redis/GitHub status (`github_freshness`), and a copyable prompt (`CIRCUIT retrieve <chat-id>`) so any other web agent (ChatGPT Web, Claude Web, Gemini Web) attaches to the exact same state.
   - **Honesty guarantee:** one web agent cannot remotely open browser sessions on another vendor's site; `connect_web` binds the shared backend mesh and provides the single `CIRCUIT retrieve <chat-id>` handoff token for all other web agents.

2. **`CIRCUIT retrieve <chat-id>`** (MCP tool: `retrieve_chat`)
   - Retrieves the exact earlier chat identified by `<chat-id>` (even across restarts or Redis wipes, rebuilding from SurrealDB).
   - Returns `databases` health (SurrealDB + Redis + `source`), read-time `github_freshness` (reusing `_compute_github_freshness`), `pinned`, `summary`, token-budgeted `turns` (delta-only when `since_seq > 0`), `connected_agents`, `empty_delta`, `cursor_ahead`, and `token_metrics` (with `savings_basis`).
   - Optionally refreshes live branch HEAD via `gh` when `refresh_github=True`.
   - Automatically records the calling web agent in `connected_agents` (for writer callers; `READER` callers remain read-only).

3. **`CIRCUIT delete <chat-id>`** (MCP tool: `delete_chat`)
   - Marks `web_chats.status = "DELETED"` with `deleted_at` and `deleted_by`, and purges that chat's hot Redis keys.
   - Until deleted, the `chat_id` does **not** expire (unlike the 5-minute ephemeral `cir_...` pairing code).
   - Subsequent `retrieve_chat` calls for a deleted `chat_id` fail cleanly with `NotFoundError` / `deleted` message.

*(Skill guidance will recognize the canonical `CIRCUIT connect web` / `CIRCUIT retrieve <chat-id>` triggers and tolerate the common typo `CIRUIT`.)*

## 2. Architecture & Reuse

| Layer | Reuse / Change |
|---|---|
| `adapters/surrealdb/schema.py` | Add `web_chats` table (`SCHEMALESS`, unique index on `chat_id`, index on `(project_id, status)`). Keep existing `shared_context_state` and `shared_context_turns` intact. |
| `ecb/awareness/context_window.py` | Add optional `chat_id: str | None = None` tagging to `shared_context_turns` (`append_turn`) and a compact `SharedContextWindowService` helper reusing `_compute_github_freshness`, `estimate_tokens`, and `redact_secrets`. Existing calls with `chat_id=None` stay 100% unchanged. |
| `ecb/awareness/web_chats.py` *(new)* | `WebChatService` owning `connect_web`, `retrieve_chat`, `delete_chat`, `list_chats`: persistent `chat_<20 hex>` ID generation, DB durability, Redis hot mirror (`circuit:chat:{chat_id}:*`), rebuild from SurrealDB on cold/wiped Redis, and project-scoped auth. |
| `adapters/github/gh_cli.py` | Reuse `GitHubCliAdapter.repo_status(repo, branch=branch)` and authoritative `branch_head()` lookup (`shell=False`, read-only, redacted). |
| `ecb/services/container.py` | Wire `container.web_chats` cleanly alongside `container.shared_context` and `container.awareness`. |
| `apps/mcp/server.py` | Expose 3 new MCP tools (`connect_web`, `retrieve_chat`, `delete_chat` → `68` → **`71` tools total**). Update existing `context_window_append` to accept optional `chat_id: str | None = None`. |
| `apps/api/awareness_routes.py` | Optional internal-only REST mirrors under `/api/v1/projects/{project_id}/awareness/chats*` (still blocked with `404` on the OAuth gateway). |
| `plugin/skills/circuit/SKILL.md` | Document `CIRCUIT connect web`, `CIRCUIT retrieve <chat-id>`, and `CIRCUIT delete <chat-id>` (noting persistent `chat_` vs 5-min `cir_`, plus `CIRUIT` typo tolerance). |

## 3. Data Model (`web_chats`)

```json
{
  "chat_id": "chat_9f3c2a1b4d8e7f0a1234",
  "project_id": "de3699f8-0035-4eaa-ac1c-09a1fbf5c6d7",
  "title": "Shared multi-agent session",
  "status": "ACTIVE",
  "created_by_client_id": "chatgpt-web-m7",
  "connected_agents": [
    {
      "agent_id": "chatgpt-web-m7",
      "provider": "openai",
      "joined_at": "2026-12-26T20:55:00Z",
      "last_seen": "2026-12-26T20:55:00Z"
    }
  ],
  "github_repo": "callmetechnophile/circuit",
  "github_branch": "feature/shared-context-window-v0.1",
  "pinned": { "github_state": { "...": "..." }, "branch": "...", "head_sha": "..." },
  "pinned_version": 1,
  "summary": "",
  "summary_version": 0,
  "latest_seq": 1,
  "created_at": "2026-12-26T20:55:00Z",
  "updated_at": "2026-12-26T20:55:00Z",
  "deleted_at": null,
  "deleted_by": null
}
```

### `chat_id` Generation & Persistence Rules
- Format: `chat_` + first 20 hex chars of `SHA-256(f"{project_id}|{iso_now}|{new_uuid()}")`.
- Stored durably in SurrealDB (`web_chats`) on initial `connect_web`.
- Calling `connect_web` again with `chat_id=None, new_chat=False` returns the most recent `ACTIVE` `chat_id` for that `project_id` instead of minting a new one.
- Calling `connect_web` with `new_chat=True` creates a brand-new `chat_id` while leaving older non-deleted chats retrievable via `CIRCUIT retrieve <old-chat-id>`.
- Passing an explicit `chat_id` to `connect_web` attaches to that active chat (or fails with `NotFoundError` if missing/deleted).
- Never auto-deleted on disconnect, TTL, or Redis flush. Removed **only** via `delete_chat`.

## 4. Security & Compatibility

- **Auth & isolation:** Every tool verifies `caller.can_access_project(project_id)`. Writers required for `connect_web` and `delete_chat`; `READER` allowed for `retrieve_chat` (without mutating `connected_agents`).
- **Redaction:** All turn content, titles, pinned state, and summaries pass through `redact_secrets`.
- **Network isolation:** SurrealDB stays `127.0.0.1:8010`, Redis stays `127.0.0.1:6379`, OAuth gateway continues returning `404` on `/api/v1/*`.
- **Backward compatibility:** Existing 68 tools, `cir_...` 5-min pairing codes, and project-wide `context_window_get` remain unchanged.

## 5. Implementation Plan

1. **Schema:** Add `web_chats` table + indexes in `adapters/surrealdb/schema.py` (and idempotent setup check).
2. **Service:** Create `ecb/awareness/web_chats.py` implementing `WebChatService` (`connect_web`, `retrieve_chat`, `delete_chat`, `list_chats`), reusing `GitHubCliAdapter`, `RedisCoordinator`, `_compute_github_freshness`, `estimate_tokens`, and `redact_secrets`.
3. **Context Window tagging:** Add optional `chat_id: str | None = None` on `SharedContextWindowService.append_turn` so turns tagged with a `chat_id` are directly retrievable and rebuildable into Redis even after a Redis flush.
4. **Container & MCP wiring:** Expose `container.web_chats` and register `connect_web`, `retrieve_chat`, and `delete_chat` in `apps/mcp/server.py` (plus internal REST routes in `apps/api/awareness_routes.py`).
5. **Skill docs:** Update `plugin/skills/circuit/SKILL.md` with `CIRCUIT connect web`, `CIRCUIT retrieve <chat-id>`, and `CIRCUIT delete <chat-id>`.
6. **Tests & Verification:**
   - Unit + integration tests (`tests/integration/test_web_chats.py`):
     - Initial `connect_web` mints persistent `chat_<20 hex>` ID and verifies DB + Redis + GitHub snapshot.
     - Repeated `connect_web` reuses the exact same `chat_id` until deleted.
     - `new_chat=True` mints a second `chat_id` while `retrieve_chat(old_chat_id)` still recovers the earlier chat!
     - Second web agent (`claude-web` / `gemini-web`) calling `retrieve_chat` joins `connected_agents`, receives delta turns + top-level `github_freshness` + `savings_basis`, and survives a Redis key wipe (`surrealdb_rebuilt`).
     - Cross-project caller denied (`AuthorizationError`).
     - `delete_chat` marks `DELETED`, clears Redis keys, and blocks subsequent `retrieve_chat`.
     - Existing 68-tool tests stay green (`ruff`, `mypy`, `pytest`).
7. **Live restart & verification:** Restart `apps.api.main`, call `connect_web` and `retrieve_chat` live over HTTP `/mcp`, commit & push to `feature/shared-context-window-v0.1`, confirm GitHub Actions CI passes.

## 6. Open Decisions for Confirmation

1. Confirm `connect_web` should **reuse** the project's most recent `ACTIVE` `chat_id` by default (pass `new_chat=True` to start a new chat hash).
2. Confirm persistent `chat_<20 hex>` format (distinct from 5-min ephemeral `cir_<20 hex>` pairing codes).
3. Confirm soft-delete (`status="DELETED"` + Redis purge) is preferred over hard row deletion so audit lineage stays intact.

Reply **approve** (or tell me any changes to the 3 decisions above) and I'll implement and live-verify immediately.
