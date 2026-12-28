# CIRCUIT ↔ Cuprum Dedicated MCP Bridge Spec (`cuprum_*`)

**Status:** DRAFT — awaiting user confirmation before editing application code  
**Branch (on approval):** `feature/cuprum-mcp-bridge-v0.1` (from `main` @ `041c92f`, `75` MCP tools)  
**Supersedes:** `docs/cuprum-research-bridge-spec.md` (earlier 8-tool CLI-only draft)

## 1. Verified Upstream Reality (Inspected Live)

- **`cuprum_mcp` & `cuprum_controller`:** Not yet built/installed in WSL `/usr/local/bin` (only `cuprum` and `cuprumd` exist); `cuprum_mcp` lives on `D:\cuprum` branch `origin/hpc/h7-mcp-controlled-interface-v2` (not merged to Cuprum's `main`). Ports `9108`, `8444`, `4222` are not currently listening. Live HPC tests will be marked **`NOT TESTED`** until those services run.
- **Exact `cuprum_mcp` stdio CLI & framing:**
  - `cuprum_mcp --db <sqlite_path> --cluster-id <uuid> --client-id <uuid> [--registry <json>] [--mock-openpbs]`
  - Supports newline-delimited JSON-RPC 2.0 (and `Content-Length` framing).
- **Exact upstream argument mapping (`additionalProperties: false` on read tools!):**
  - `cuprum_get_job_status(cluster_id, job_id)` → `get_job_status({"pbs_job_id": job_id})`
  - `cuprum_get_job_allocation(cluster_id, job_id)` → `get_job_allocation({"pbs_job_id": job_id})`
  - `cuprum_get_execution_provenance(job_id)` → `get_execution_provenance({"workload_id": job_id})`
  - `cuprum_get_resource_utilization(cluster_id, scope=None)` → `get_resource_utilization({"scope_id": scope})` (omit if `None`)
  - `cuprum_list_jobs(cluster_id, state=None)` → `list_jobs({})` (+ client-side `state` filter if set)
  - `cuprum_search_engineering_tools(query, category=None, verified_only=False)` → `search_engineering_tools({"query": query, "limit": 50})` (+ client-side `category`/`verified_only` filter)
  - `cuprum_submit_workload(...)` → `submit_workload` (requires `tool_id`, `image_digest`, `cpu_cores`, `memory_bytes`, `idempotency_key`, `approval_id`; rejects missing fields fail-closed before calling upstream)
  - `cuprum_cancel_workload(cluster_id, job_id, approval_id)` → `cancel_workload({"pbs_job_id": job_id, "approval_id": approval_id})`
- **`cuprum_controller` loopback HTTP:**
  - Metrics: `http://127.0.0.1:9108/metrics`
  - Admin Panel / Service Requests: `http://127.0.0.1:8444/api/admin/requests` (Bearer token from `ECB_CUPRUM_ADMIN_TOKEN` or `ECB_CUPRUM_ADMIN_TOKEN_FILE` — never hardcoded; loop-back checked)
  - Optional NATS JetStream (`127.0.0.1:4222`): metadata hook only (`cuprum.tools.*`, `cuprum.jobs.*`, `cuprum.circuit.*`, `cuprum.admin.requests.*`); degrades gracefully if absent.

## 2. Redis Namespace Isolation (Strict)

| Owner | Prefix | Stored Data |
|---|---|---|
| **CIRCUIT** *(unchanged)* | `circuit:awareness:{project_id}:*` | Presence, events, wakeup, task leases |
| **Cuprum bridge** | `cuprum:tool:{tool_id}:{key}` | Tool metadata cache (TTL) |
| **Cuprum bridge** | `cuprum:sim:{sha256}` | Deterministic cache pointer (`SHA-256` of canonical `{tool_id, tool_version, image_digest, inputs, flags}`) — **metadata/pointer only, no large binaries** |
| **Cuprum bridge** | `cuprum:agent:{run_id}:lease` | Atomic `SET NX EX` dedupe lease per autonomous step |
| **Cuprum bridge** | `cuprum:circuit:{project_id}:{key}` | Workflow state pointer |
| **Cuprum bridge** | `cuprum:admin:{request_id}` | Service request status pointer |

All Redis helpers live in `adapters/cuprum/cache.py` (reusing the underlying connection pool or loopback URL cleanly without ever touching `circuit:awareness:*` keys) and degrade cleanly when Redis is down.

## 3. File-Change Plan

| File | Action | Purpose |
|---|---|---|
| `ecb/config.py` | Edit | Add `cuprum_*` env settings (`cuprum_enabled`, `cuprum_mcp_bin`, `cuprum_mcp_db_path`, `cuprum_mcp_cluster_id`, `cuprum_mcp_client_id`, `cuprum_mcp_registry_path`, `cuprum_mcp_mock_openpbs`, `cuprum_wsl_distro`, `cuprum_metrics_url`, `cuprum_admin_url`, `cuprum_admin_token`, `cuprum_admin_token_file`, `cuprum_nats_url`, `cuprum_timeout_seconds`, `cuprum_max_output_bytes`, `cuprum_sim_cache_ttl_seconds`, `cuprum_lease_ttl_seconds`). |
| `adapters/cuprum/__init__.py` | New | Package exports. |
| `adapters/cuprum/models.py` | New | Pydantic input/output schemas for all 16 tools, deterministic `compute_sim_cache_key(...)`, `DEGRADED_UNAVAILABLE` envelope, and `bound_and_redact(...)` (reusing `ecb.awareness.models.redact_secrets`). |
| `adapters/cuprum/cache.py` | New | Isolated `cuprum:*` Redis helper (`cuprum:sim:{sha256}`, `cuprum:tool:*`, `cuprum:agent:{run_id}:lease`, `cuprum:circuit:*`, `cuprum:admin:*`) with graceful degradation when Redis is unavailable. |
| `adapters/cuprum/client.py` | New | Fail-closed stdio JSON-RPC client for `cuprum_mcp` (`shell=False`, strict allowlist, upstream arg mapping, timeout, redaction, truncation) + loopback HTTP client for `127.0.0.1:8444/api/admin/requests` and `127.0.0.1:9108/metrics` + optional NATS event hook (graceful offline fallback). |
| `adapters/cuprum/service.py` | New | `CuprumBridgeService` implementing all 16 operations: RBAC enforcement (`READER` blocked from mutations & privileged requests), mandatory `approval_id` + `idempotency_key`, `cuprum:sim:{sha256}` cache hit/miss short-circuiting, and `cuprum_orchestrate_workflow` integrating with `OrchestratorService` + `SharedContextWindowService`. |
| `ecb/services/container.py` | Edit | Wire `container.cuprum` cleanly alongside `container.orchestrator` & `container.shared_context`. |
| `apps/mcp/server.py` | Edit | Register all 16 `cuprum_*` MCP tools (`75 → 91` tools total) + brief rule `(9)` in `FastMCP.instructions`. |
| `tests/unit/test_cuprum_bridge.py` | New | Mocked unit tests: all 16 tool schemas, upstream arg mapping (`pbs_job_id`, `workload_id`, `scope_id`), RBAC split, `approval_id` + `idempotency_key` enforcement, Redis namespace isolation (`cuprum:*` vs `circuit:awareness:*`), deterministic `cuprum:sim:{sha256}` cache hit/miss short-circuit, secret redaction & output bounding, offline `DEGRADED_UNAVAILABLE` degradation, and bounded autonomous DAG loop (`max_iterations`, parallel independent branches, `FAILED` halt). |
| `tests/integration/test_cuprum_bridge_integration.py` | New | Full `ServiceContainer` + SurrealDB integration test (mocked `cuprum_mcp` & Admin HTTP transport, real SurrealDB + Redis if up) verifying `orchestrator` + `shared_context` provenance logging (`tool_id`, `tool_version`, `image_digest`, `cache_hit`, `exit_code`, `artifact_sha256`). Live `cuprum_mcp`/HPC checks auto-skip and are reported `NOT TESTED` when unavailable. |
| Hardcoded tool-count tests (`6` files) | Edit | Update `75 → 91` assertions (`test_chatgpt_tunnel_m7.py`, `test_gemini_connected_apps.py`, `test_m7_live_acceptance_local.py`, `test_m8_connections_api_and_ui.py`, `test_m8_oauth_gateway.py`, `test_surrealdb_live.py`). |

## 4. Security & Fail-Closed Rules

- **Zero raw execution:** CIRCUIT never runs engineering binaries directly or passes shell strings (`shell=False` always).
- **RBAC:** `READER` permitted for the 11 read-only tools only; denied on `cuprum_request_service`, `cuprum_submit_workload`, `cuprum_cancel_workload`, and `cuprum_orchestrate_workflow` (when mutating/submitting).
- **Mutations:** `cuprum_submit_workload` requires non-empty `approval_id` + `idempotency_key` + `image_digest` + `cpu_cores` + `memory_bytes`; `cuprum_cancel_workload` requires non-empty `approval_id`.
- **Loopback & secrets:** Reject non-loopback `cuprum_admin_url`/`cuprum_metrics_url` by default (configurable warning), never log/return Bearer tokens, run every arg/output/error through `redact_secrets`, bound outputs to `cuprum_max_output_bytes` (default `16_384` chars for LLM context safety; upstream max `64 KiB`).
- **Fail-closed:** Unreachable `cuprum_mcp`, Admin Panel, Redis, or NATS returns structured `{"status": "DEGRADED_UNAVAILABLE", "available": false, ...}` without fabricating outputs.

## 5. Verification Plan

1. `ruff check ecb adapters apps contracts scripts tests install`
2. `mypy ecb adapters apps contracts scripts`
3. `pytest tests/unit tests/integration/test_cuprum_bridge_integration.py -v`
4. Report exact pass/fail counts and mark live `cuprum_mcp` / `cuprum_controller` / OpenPBS tests `NOT TESTED` if those binaries/services are not running.

---

Reply **confirm** / **approve** (or note any tweaks) and I'll create `feature/cuprum-mcp-bridge-v0.1` and implement everything cleanly.
