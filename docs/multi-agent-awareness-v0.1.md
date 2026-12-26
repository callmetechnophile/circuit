# Multi-Agent Awareness Layer V0.1

> **Status:** Draft implementation on `feature/multi-agent-awareness-v0.1` (`architecture/multi-agent-awareness-v0.1`, handoff `c77b6a25-f2e4-43b5-91f3-72dbd09c672c`). No frozen engineering decisions modified.

## Architecture

- **SurrealDB (`127.0.0.1:8010`) — Durable source of truth:**
  - `agent_identities` (project-scoped `agent_id`, distinct from transport `session_id`)
  - `agent_progress` (latest self-reported status/task/summary/blocker/artifacts)
  - `awareness_events` (monotonic durable outbox & replay log with `relayed_to_redis` tracking)
  - `awareness_findings` (append-only attributed findings preserving conflicts)
- **Redis (`127.0.0.1:6379`) — Loopback-only real-time coordination:**
  - Expiring advisory presence TTL keys (`circuit:awareness:<pid>:presence:<aid>`)
  - Short-lived task leases via `SET NX EX` (`circuit:awareness:<pid>:lease:<tid>`)
  - Ordered **Redis Streams** (`XADD` with `MAXLEN ~`, `circuit:awareness:<pid>:events`)
  - **Pub/Sub** (`circuit:awareness:<pid>:wakeup`) strictly as wake-up signal — never authoritative
- **TimescaleDB:** Intentionally deferred for V0.1.

## Setup (Local Optional Redis)

```bash
# Install optional dependency
pip install -e ".[awareness]"

# Start loopback-only Redis 7 container (never expose externally)
podman run -d --rm --name circuit-redis-local -p 127.0.0.1:6379:6379 docker.io/library/redis:7-alpine
```

Environment settings (`ECB_*`):
- `ECB_REDIS_ENABLED=true`
- `ECB_REDIS_URL=redis://127.0.0.1:6379/0`
- `ECB_AWARENESS_PRESENCE_TTL_SECONDS=90`
- `ECB_AWARENESS_LEASE_TTL_SECONDS=60`
- `ECB_AWARENESS_STREAM_MAXLEN=10000`
- `ECB_AWARENESS_MAX_PAYLOAD_BYTES=16384`

## MCP Tools (7 New → 60 Total)

- `agent_register`, `agent_heartbeat`, `agent_list`
- `agent_progress_publish`, `agent_finding_publish`
- `awareness_snapshot`, `awareness_events_replay`

## FastAPI Endpoints (Internal Only — Not on OAuth Gateway)

Mounted under `/api/v1/projects/{project_id}/awareness/*`:
- `POST/GET /agents`, `POST /agents/{agent_id}/heartbeat`
- `POST /progress`, `POST /findings`
- `GET /snapshot`, `GET /events?after_cursor=...`, `POST /relay`, `GET /health`

## Failure Modes & Guarantees

- **Redis outage / restart:** Writes remain durable in SurrealDB (`relayed_to_redis=false`). `replay_events()` falls back automatically to `surrealdb_fallback` when Redis is unreachable or missing retained events. Once Redis recovers, `POST /relay` catches up missed outbox events.
- **Stale presence TTL:** Missing heartbeat marks `presence_status: "stale"` — **never** mutates durable `agent_progress.status` or implies task failure/completion.
- **Conflicting findings:** Stored as separate append-only records in `awareness_findings` with author attribution and timestamps.
- **Security:** Project isolation & RBAC enforced on every read/write; `READER` denied mutations; credential patterns (`sk-`, `gh*_`, `ecb_key_`, `Bearer ...`, private keys) redacted prior to persistence or Redis broadcast. Redis is never exposed through the OAuth gateway.
