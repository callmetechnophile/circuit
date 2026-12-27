# CIRCUIT — General Autonomous Multi-Account Orchestrator Spec (V0.1)

**Status:** DRAFT (awaiting user approval before implementation)  
**Branch:** `feature/shared-context-window-v0.1`  
**Base commit:** `07c6dee`  
**Scope:** Applies to **all** CIRCUIT projects (domain-agnostic; zero project-specific hardcoding).  
**Frozen constraints respected:** `ADR-M7-LIVE-1` (SurrealDB loopback `127.0.0.1:8010`), Redis loopback `127.0.0.1:6379`, read-only allowlisted `gh` CLI, OAuth gateway blocks `/api/v1/*`.

## 1. Goal & User Flow

Whenever a user invokes **CIRCUIT** on **any project** (`CIRCUIT start` / `orchestrator_start`), CIRCUIT executes this exact 4-step workflow:

1. **Discover live connected accounts:** Count and list every currently connected account/agent for that project (deduplicated across active `tunnel_sessions`, live `agent_identities` within heartbeat TTL, and `web_chats.connected_agents`), reporting `account_id`, `provider`, `client_type`, `transport`, `status`, and `last_seen`.
2. **Verify infrastructure health:**
   - **SurrealDB** (`127.0.0.1:8010`): real `health_check()` round-trip (not assumed `True`).
   - **Redis** (`127.0.0.1:6379`): live ping (`healthy` | `degraded_unreachable` | `degraded_driver_missing`).
   - **GitHub** (optional, read-only `gh` CLI branch HEAD freshness).
3. **Ask the user to assign each account a job (mandatory gate):**
   - Return `status: "AWAITING_ASSIGNMENTS"` and a clear `ask_user_prompt` listing every connected account.
   - For each account, the user chooses:
     - **`work`** — an explicit job description (plus optional `depends_on` list or `stage_order`), **or**
     - **`idle`** — park the account so the loop skips it cleanly.
   - **No work begins** until `orchestrator_assign` records the user's assignments.
4. **Execute assigned jobs in an autonomous loop:**
   - Every connected account polls/advances via `orchestrator_tick` or simply by receiving the bare `chat_...` hash (`retrieve_chat`).
   - **`idle`** accounts immediately return `STAY_IDLE` (zero wasted tokens, zero mutations).
   - **`WAITING_ON_DEPS`** accounts return `WAIT` naming the upstream account(s) still running/pending.
   - **`READY`** accounts atomically claim a lease (`IN_PROGRESS`), receive their assigned `job` + upstream outputs, execute, and call `orchestrator_complete`.
   - `orchestrator_complete` appends redacted output to `shared_context_turns` (tagged with `chat_id`), marks the job `DONE` (or `FAILED`), automatically promotes unblocked downstream jobs from `WAITING_ON_DEPS` → `READY`, and marks the run `COMPLETE` once all non-idle jobs finish.
   - Safety caps: `max_iterations` (default `10`), Redis `SET NX EX` lease (with DB fallback) preventing duplicate execution, explicit `FAILED` surfacing without fabricating results.

> **Honest architectural constraint:** CIRCUIT is an MCP backend and cannot remotely force closed vendor browser tabs (ChatGPT / Claude / Gemini Web) to wake up unprompted. For web agents, each connected tab enters the loop when triggered (e.g., pasting the bare `chat_...` hash or polling `orchestrator_tick`), while local IDE/scripted workers (like Antigravity) can poll `orchestrator_tick` automatically in a loop.

## 2. State Machine

```text
PREFLIGHT (discover accounts + SurrealDB + Redis + optional GitHub)
    │
    ▼
AWAITING_ASSIGNMENTS  ──(user calls orchestrator_assign)──▶  RUNNING
                                                                │
              ┌─────────────────────────────────────────────────┤
              ▼                        ▼                        ▼
      account mode="idle"      deps not all DONE        deps all DONE
        job_status=IDLE      job_status=WAITING_ON_DEPS  job_status=READY
         (stays parked)         (returns WAIT)                  │
                                                        (claim lease)
                                                                ▼
                                                     job_status=IN_PROGRESS
                                                                │
                                                  (orchestrator_complete)
                                                        ┌───────┴───────┐
                                                        ▼               ▼
                                                      DONE           FAILED
                                               (unlock downstream)  (halt/surface)
                                                        │
                                        (all work jobs DONE)
                                                        ▼
                                                     COMPLETE
```

## 3. Minimal File & Module Changes

| File | Change |
|---|---|
| `ecb/awareness/orchestrator.py` *(new)* | `OrchestratorService` implementing `start`, `assign`, `tick`, `complete`, reusing `SurrealDatabase.health_check()`, `RedisCoordinator`, `WebChatService`, `SharedContextWindowService`, `TunnelService` session list, and `AwarenessService` agents. Stores state durably in `web_chats.pinned.orchestrator` (mirrored to Redis hot cache). |
| `ecb/services/container.py` | Wire `container.orchestrator` cleanly alongside `container.web_chats`. |
| `apps/mcp/server.py` | Expose 4 new project-scoped MCP tools (`71 → 75` tools total): `orchestrator_start`, `orchestrator_assign`, `orchestrator_tick`, `orchestrator_complete`. Update `FastMCP.instructions` with rule `(8)` for `CIRCUIT start` and bare-hash orchestrator dispatch. |
| `ecb/awareness/web_chats.py` | Update `retrieve_chat()`'s `autonomous_directive` to adapt dynamically when `pinned.orchestrator` is present (`AWAITING_ASSIGNMENTS` vs `RUNNING` vs `COMPLETE`). |
| `plugin/skills/circuit/SKILL.md` | Document `CIRCUIT start` (preflight → ask user for per-account `work`/`idle` assignments → autonomous loop). |
| `tests/integration/test_orchestrator.py` *(new)* | End-to-end tests covering account discovery, real SurrealDB + Redis health checks, `AWAITING_ASSIGNMENTS` gate, `work` vs `idle` assignment, sequential dependency unlocking, parallel ready jobs, duplicate-claim lease safety, Redis wipe recovery, cross-project denial, `READER` denial, and `max_iterations` / `FAILED` handling. |

## 4. MCP Tool Contracts (4 New Tools → 75 Total)

1. **`orchestrator_start(project_id=None, chat_id=None, title="CIRCUIT session", new_chat=False, include_github=True, max_iterations=10)`**
   - Discovers connected accounts, checks SurrealDB (`health_check()`) + Redis (`health()`) + optional GitHub, creates/reuses persistent `chat_id`, sets `orchestrator.status = "AWAITING_ASSIGNMENTS"`, returns `connected_accounts`, `connected_count`, `databases`, `github_freshness`, `chat_id`, and `ask_user_prompt`.
2. **`orchestrator_assign(chat_id, assignments, execution_mode="sequential")`**
   - `assignments`: `{ "<account_id>": { "mode": "work" | "idle", "job": "...", "depends_on": [...] } }`
   - Validates every `mode`, ensures `work` entries have non-empty `job`, sets `IDLE` / `READY` / `WAITING_ON_DEPS`, flips `status = "RUNNING"`, returns dispatch summary + pasteable `chat_id`.
3. **`orchestrator_tick(chat_id, agent_id=None, provider="web", claim=True)`**
   - Returns `{ action: "ASK_USER" | "STAY_IDLE" | "WAIT" | "EXECUTE_JOB" | "ALREADY_IN_PROGRESS" | "COMPLETE" | "HALTED_FAILED" | "MAX_ITERATIONS", ... }`.
   - When `action == "EXECUTE_JOB"`, atomically marks `IN_PROGRESS` (if `claim=True`) and includes `job`, `upstream_outputs`, `cursor`, and `complete_instruction`.
4. **`orchestrator_complete(chat_id, agent_id, content, status="DONE", error=None, provider="web", idempotency_key=None)`**
   - Appends redacted result into `shared_context_turns` (tagged with `chat_id`), marks job `DONE`/`FAILED`, unlocks downstream dependents, and marks run `COMPLETE` when all non-idle jobs finish.

## 5. Security & Compatibility

- Project-scoped access enforced on all 4 tools; `READER` cannot start, assign, claim, or complete jobs.
- All job descriptions, outputs, and errors pass through `redact_secrets`.
- SurrealDB stays `127.0.0.1:8010`, Redis stays `127.0.0.1:6379`.
- Zero breaking changes to the existing 71 tools or `web_chats` records without `orchestrator` metadata.
- Update any tests asserting hardcoded tool count `71 → 75`.

## 6. Verification Plan

1. `ruff check` + `mypy` on all new/modified files.
2. `pytest tests/integration/test_orchestrator.py tests/integration/test_web_chats.py tests/integration/test_shared_context_window.py -v` + update & pass tool-count assertions.
3. Commit & push to `feature/shared-context-window-v0.1`, confirm GitHub Actions CI passes.
4. Restart `apps.api.main` and live-verify `orchestrator_start` → `orchestrator_assign` → `orchestrator_tick` → `orchestrator_complete` over `http://127.0.0.1:8050/mcp` on the real project.

## 7. Quick Confirmation Before Implementing

1. Confirm `execution_mode="sequential"` default when the user assigns jobs without explicit `depends_on` (or `"parallel"` default so all `work` accounts start immediately)?
2. Confirm **4 new tools** (`orchestrator_start`, `orchestrator_assign`, `orchestrator_tick`, `orchestrator_complete` → `75` total) with `AWAITING_ASSIGNMENTS` hard gate before any work starts?
3. Confirm `max_iterations=10` default safety cap?

Reply **approve** (or tell me any tweaks) and I'll implement, test, push, and live-verify immediately.
