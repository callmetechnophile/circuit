"""Governed Cuprum MCP Bridge service exposing all 16 `cuprum_*` operations."""

from __future__ import annotations

import contextlib
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from adapters.cuprum.cache import CuprumRedisCache
from adapters.cuprum.client import CuprumMcpClient
from adapters.cuprum.models import (
    DagStep,
    WorkloadResources,
    bound_and_redact,
    compute_sim_cache_key,
    degraded_response,
    validate_image_digest,
    validate_safe_id,
)
from ecb.awareness.context_window import SharedContextWindowService
from ecb.awareness.models import redact_secrets
from ecb.awareness.orchestrator import OrchestratorService
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, ValidationDomainError
from ecb.domain.models import new_uuid
from ecb.security.context import CallerContext


class CuprumBridgeService:
    """Proxies, caches, governs, and orchestrates Cuprum engineering tools safely."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: CuprumMcpClient | None = None,
        cache: CuprumRedisCache | None = None,
        shared_context: SharedContextWindowService | None = None,
        orchestrator: OrchestratorService | None = None,
    ) -> None:
        self._settings = settings
        self._client = client or CuprumMcpClient(settings)
        self._cache = cache or CuprumRedisCache(settings)
        self._shared_context = shared_context
        self._orchestrator = orchestrator

    def close(self) -> None:
        self._cache.close()

    @staticmethod
    def _is_writer(caller: CallerContext) -> bool:
        if caller.is_admin:
            return True
        return bool(caller.roles) and caller.roles != frozenset({Role.READER})

    @staticmethod
    def _require_authenticated(caller: CallerContext) -> None:
        if not caller.client_id:
            raise AuthorizationError("Authenticated caller required.")

    @staticmethod
    def _require_writer(caller: CallerContext, project_id: str | None = None) -> None:
        if project_id and not caller.can_access_project(project_id):
            raise AuthorizationError(
                f"Client '{caller.client_id}' is not authorized for project '{project_id}'."
            )
        if not CuprumBridgeService._is_writer(caller):
            raise AuthorizationError(
                "READER role cannot submit, cancel, or request privileged Cuprum mutations."
            )

    # ------------------------------------------------------------------
    # 1. Read-Only Discovery & Telemetry (11 tools; safe for READER)
    # ------------------------------------------------------------------

    def list_clusters(self, caller: CallerContext) -> dict[str, Any]:
        self._require_authenticated(caller)
        return self._client.call_tool("list_clusters", {})

    def list_nodes(self, caller: CallerContext, cluster_id: str) -> dict[str, Any]:
        self._require_authenticated(caller)
        cid = validate_safe_id(cluster_id, "cluster_id")
        return self._client.call_tool("list_nodes", {"cluster_id": cid})

    def get_node_resources(
        self, caller: CallerContext, cluster_id: str, node_id: str
    ) -> dict[str, Any]:
        self._require_authenticated(caller)
        _ = validate_safe_id(cluster_id, "cluster_id")
        nid = validate_safe_id(node_id, "node_id")
        # Upstream `cuprum_mcp` enforces additionalProperties:false with required `node_id`
        return self._client.call_tool("get_node_resources", {"node_id": nid})

    def get_cluster_capacity(self, caller: CallerContext, cluster_id: str) -> dict[str, Any]:
        self._require_authenticated(caller)
        cid = validate_safe_id(cluster_id, "cluster_id")
        return self._client.call_tool("get_cluster_capacity", {"cluster_id": cid})

    def list_queues(self, caller: CallerContext, cluster_id: str) -> dict[str, Any]:
        self._require_authenticated(caller)
        _ = validate_safe_id(cluster_id, "cluster_id")
        # Upstream `list_queues` takes no arguments (additionalProperties:false)
        return self._client.call_tool("list_queues", {})

    def list_jobs(
        self, caller: CallerContext, cluster_id: str, state: str | None = None
    ) -> dict[str, Any]:
        self._require_authenticated(caller)
        _ = validate_safe_id(cluster_id, "cluster_id")
        res = self._client.call_tool("list_jobs", {})
        if state and res.get("status") == "OK":
            want = state.strip().lower()
            raw_data = res.get("data")
            items = raw_data if isinstance(raw_data, list) else (
                raw_data.get("jobs", []) if isinstance(raw_data, dict) else []
            )
            filtered = [
                j
                for j in items
                if isinstance(j, dict)
                and want
                in {
                    str(j.get("normalized_state") or "").lower(),
                    str(j.get("raw_pbs_state") or "").lower(),
                    str(j.get("state") or "").lower(),
                    str(j.get("status") or "").lower(),
                }
            ]
            res = {**res, "data": filtered, "filtered_state": state}
        return res

    def get_job_status(
        self, caller: CallerContext, cluster_id: str, job_id: str
    ) -> dict[str, Any]:
        self._require_authenticated(caller)
        _ = validate_safe_id(cluster_id, "cluster_id")
        jid = validate_safe_id(job_id, "job_id")
        # Map wrapper `job_id` -> upstream `pbs_job_id`
        return self._client.call_tool("get_job_status", {"pbs_job_id": jid})

    def get_job_allocation(
        self, caller: CallerContext, cluster_id: str, job_id: str
    ) -> dict[str, Any]:
        self._require_authenticated(caller)
        _ = validate_safe_id(cluster_id, "cluster_id")
        jid = validate_safe_id(job_id, "job_id")
        return self._client.call_tool("get_job_allocation", {"pbs_job_id": jid})

    def get_resource_utilization(
        self, caller: CallerContext, cluster_id: str, scope: str | None = None
    ) -> dict[str, Any]:
        self._require_authenticated(caller)
        _ = validate_safe_id(cluster_id, "cluster_id")
        args: dict[str, Any] = {}
        if scope:
            args["scope_id"] = validate_safe_id(scope, "scope")
        return self._client.call_tool("get_resource_utilization", args)

    def search_engineering_tools(
        self,
        caller: CallerContext,
        query: str,
        category: str | None = None,
        verified_only: bool = False,
    ) -> dict[str, Any]:
        self._require_authenticated(caller)
        safe_q = str(redact_secrets(query)).strip()[:120]
        if not safe_q:
            raise ValidationDomainError("query must not be empty.")
        sig = hashlib.sha256(
            f"{safe_q.lower()}|{category or ''}|{int(verified_only)}".encode()
        ).hexdigest()[:16]
        cache_key = self._cache.tool_key("catalog", f"q_{sig}")
        cached = self._cache.get_json(cache_key)
        if cached is not None:
            return {**cached, "cache_hit": True}

        res = self._client.call_tool("search_engineering_tools", {"query": safe_q, "limit": 50})
        if res.get("status") == "OK":
            raw_data = res.get("data")
            items = raw_data if isinstance(raw_data, list) else (
                raw_data.get("tools", []) if isinstance(raw_data, dict) else []
            )
            filtered: list[dict[str, Any]] = []
            want_cat = category.strip().lower() if category else ""
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_cat = str(item.get("category_id") or item.get("category") or "").lower()
                if want_cat and item_cat != want_cat:
                    continue
                is_verified = (
                    str(item.get("verification_status") or "").lower() == "verified"
                    or bool(item.get("verified"))
                )
                if verified_only and not is_verified:
                    continue
                filtered.append(item)
            out = {**res, "data": filtered, "cache_hit": False}
            self._cache.set_json(
                cache_key, out, ttl_seconds=self._settings.cuprum_tool_cache_ttl_seconds
            )
            return out
        return res

    def get_execution_provenance(self, caller: CallerContext, job_id: str) -> dict[str, Any]:
        self._require_authenticated(caller)
        jid = validate_safe_id(job_id, "job_id")
        # Map wrapper `job_id` -> upstream `workload_id`
        return self._client.call_tool("get_execution_provenance", {"workload_id": jid})

    # ------------------------------------------------------------------
    # 2. Service Request Governance (Admin Panel, 2 tools)
    # ------------------------------------------------------------------

    def request_service(
        self,
        caller: CallerContext,
        *,
        tool_id: str,
        action: str,
        project_id: str,
        requested_resources: dict[str, Any],
        reason: str,
        source: str = "circuit",
    ) -> dict[str, Any]:
        self._require_writer(caller, project_id)
        safe_tool = validate_safe_id(tool_id, "tool_id")
        safe_action = validate_safe_id(action, "action")
        redacted_resources = bound_and_redact(requested_resources, max_bytes=4096)
        body = {
            "tool_id": safe_tool,
            "action": safe_action,
            "project_id": project_id,
            "requester": caller.client_id,
            "requested_resources_json": json.dumps(
                redacted_resources, sort_keys=True, separators=(",", ":")
            ),
            "reason": str(redact_secrets(reason)).strip()[:500],
            "source": str(source).strip()[:64] or "circuit",
        }
        res = self._client.admin_request("POST", body=body)
        if res.get("status") != "OK":
            return res
        raw_data = res.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        req_id = str(data.get("request_id") or new_uuid())
        req_status = str(data.get("status") or "pending")
        self._cache.set_json(
            self._cache.admin_key(req_id),
            {
                "request_id": req_id,
                "status": req_status,
                "tool_id": safe_tool,
                "project_id": project_id,
                "source": body["source"],
            },
            ttl_seconds=self._settings.cuprum_admin_cache_ttl_seconds,
        )
        self._client.emit_event(
            "cuprum.admin.requests.pending",
            {"request_id": req_id, "tool_id": safe_tool, "project_id": project_id},
        )
        return {
            "available": True,
            "status": req_status,
            "request_id": req_id,
            "tool_id": safe_tool,
            "project_id": project_id,
            "data": data,
        }

    def list_service_requests(
        self,
        caller: CallerContext,
        *,
        status: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        self._require_authenticated(caller)
        params: dict[str, Any] = {}
        if status:
            params["status"] = status.strip()
        if source:
            params["source"] = source.strip()
        return self._client.admin_request("GET", params=params or None)

    # ------------------------------------------------------------------
    # 3. Approval-Gated Execution Mutations (2 tools; READER denied)
    # ------------------------------------------------------------------

    def submit_workload(
        self,
        caller: CallerContext,
        *,
        cluster_id: str,
        tool_id: str,
        inputs: dict[str, Any],
        resources: dict[str, Any],
        approval_id: str,
        idempotency_key: str,
        backend: str = "openpbs",
        tool_version: str = "",
        flags: dict[str, Any] | None = None,
        use_cache: bool = True,
        project_id: str | None = None,
        walltime_seconds: int | None = None,
    ) -> dict[str, Any]:
        self._require_writer(caller, project_id)
        cid = validate_safe_id(cluster_id, "cluster_id")
        tid = validate_safe_id(tool_id, "tool_id")
        app_id = str(approval_id or "").strip()
        idem = str(idempotency_key or "").strip()
        if not app_id:
            raise ValidationDomainError("approval_id is required for submit_workload.")
        if not idem:
            raise ValidationDomainError("idempotency_key is required for submit_workload.")
        if backend.strip().lower() not in ("openpbs", "slurm", "podman"):
            raise ValidationDomainError(f"Unsupported backend '{backend}'.")

        raw_digest = str(resources.get("image_digest") or inputs.get("image_digest") or "").strip()
        try:
            digest = validate_image_digest(raw_digest)
        except ValueError as exc:
            raise ValidationDomainError(str(exc)) from exc
        parsed_res = WorkloadResources.model_validate(resources)

        cache_hash = compute_sim_cache_key(
            tool_id=tid,
            tool_version=tool_version,
            image_digest=digest,
            inputs=inputs,
            flags=flags,
        )
        if use_cache:
            hit = self._cache.get_sim_cache(cache_hash)
            if hit is not None:
                return {
                    "available": True,
                    "status": "OK",
                    "cache_hit": True,
                    "cache_key": self._cache.sim_key(cache_hash),
                    "sha256": cache_hash,
                    "tool_id": tid,
                    "tool_version": tool_version,
                    "image_digest": digest,
                    "data": hit,
                }

        upstream_args: dict[str, Any] = {
            "cluster_id": cid,
            "tool_id": tid,
            "image_digest": digest,
            "cpu_cores": parsed_res.cpu_cores,
            "memory_bytes": parsed_res.memory_bytes,
            "gpu_count": parsed_res.gpu_count,
            "idempotency_key": idem,
            "approval_id": app_id,
            "backend": backend.strip().lower(),
            "walltime_secs": int(walltime_seconds or parsed_res.walltime_seconds),
            "inputs": redact_secrets(inputs),
        }
        if tool_version.strip():
            upstream_args["tool_version"] = tool_version.strip()
        if flags:
            upstream_args["flags"] = redact_secrets(flags)

        res = self._client.call_tool(
            "submit_workload",
            upstream_args,
            timeout_seconds=float(walltime_seconds or parsed_res.walltime_seconds),
        )
        if res.get("status") == "OK":
            raw_out = res.get("data")
            data: dict[str, Any] = (
                raw_out if isinstance(raw_out, dict) else {"result": raw_out}
            )
            cache_meta = {
                "tool_id": tid,
                "tool_version": tool_version,
                "image_digest": digest,
                "artifact_sha256": data.get("artifact_sha256"),
                "job_id": data.get("pbs_job_id") or data.get("job_id"),
                "exit_code": data.get("exit_code", 0),
                "backend": backend.strip().lower(),
            }
            if use_cache:
                self._cache.set_sim_cache(cache_hash, cache_meta)
            self._client.emit_event(
                "cuprum.jobs.submitted",
                {"tool_id": tid, "sha256": cache_hash, "cluster_id": cid},
            )
            return {
                **res,
                "cache_hit": False,
                "cache_key": self._cache.sim_key(cache_hash),
                "sha256": cache_hash,
                "tool_id": tid,
                "tool_version": tool_version,
                "image_digest": digest,
                "artifact_sha256": data.get("artifact_sha256"),
                "exit_code": data.get("exit_code", 0),
            }
        return {
            **res,
            "cache_hit": False,
            "sha256": cache_hash,
            "tool_id": tid,
            "tool_version": tool_version,
            "image_digest": digest,
        }

    def cancel_workload(
        self,
        caller: CallerContext,
        *,
        cluster_id: str,
        job_id: str,
        approval_id: str,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_writer(caller, project_id)
        _ = validate_safe_id(cluster_id, "cluster_id")
        jid = validate_safe_id(job_id, "job_id")
        app_id = str(approval_id or "").strip()
        if not app_id:
            raise ValidationDomainError("approval_id is required for cancel_workload.")
        res = self._client.call_tool(
            "cancel_workload", {"pbs_job_id": jid, "approval_id": app_id}
        )
        if res.get("status") == "OK":
            self._client.emit_event("cuprum.jobs.cancelled", {"pbs_job_id": jid})
        return res

    # ------------------------------------------------------------------
    # 4. Multi-Agent & Autonomous Loop Orchestration (1 tool)
    # ------------------------------------------------------------------

    def orchestrate_workflow(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        chat_id: str,
        dag_steps: list[dict[str, Any]],
        execution_mode: str = "sequential",
        max_iterations: int = 10,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        """Run a bounded DAG of Cuprum steps, logging provenance to CIRCUIT's shared window."""
        self._require_writer(caller, project_id)
        if not dag_steps:
            raise ValidationDomainError("dag_steps must contain at least one step.")
        if max_iterations < 1 or max_iterations > 100:
            raise ValidationDomainError("max_iterations must be between 1 and 100.")
        mode = execution_mode.strip().lower()
        if mode not in ("sequential", "parallel"):
            raise ValidationDomainError("execution_mode must be 'sequential' or 'parallel'.")

        steps = [DagStep.model_validate(s) for s in dag_steps]
        step_ids = [s.step_id for s in steps]
        if len(step_ids) != len(set(step_ids)):
            raise ValidationDomainError("dag_steps contains duplicate step_id values.")

        # Apply implicit sequential deps when mode='sequential' and depends_on omitted
        if mode == "sequential":
            for i in range(1, len(steps)):
                if not steps[i].depends_on:
                    steps[i].depends_on = [steps[i - 1].step_id]

        run_id = f"{chat_id}:{new_uuid()[:8]}"
        lease = self._cache.acquire_run_lease(run_id, caller.client_id)
        if not lease["acquired"]:
            return degraded_response(
                "cuprum_orchestrator",
                f"Lease already held for run '{run_id}' by '{lease.get('holder')}'.",
            )

        completed: dict[str, dict[str, Any]] = {}
        pending = {s.step_id: s for s in steps}
        iterations = 0
        overall_status = "COMPLETE"

        try:
            while pending:
                if iterations >= max_iterations:
                    overall_status = "MAX_ITERATIONS"
                    break
                ready = [
                    s
                    for s in pending.values()
                    if all(dep in completed for dep in s.depends_on)
                ]
                if not ready:
                    overall_status = "FAILED"
                    break

                batch = ready if mode == "parallel" else [ready[0]]
                iterations += 1

                def _exec_step(step: DagStep) -> tuple[str, dict[str, Any]]:
                    res_dict = step.resources.model_dump() if step.resources else {}
                    if step.image_digest:
                        res_dict["image_digest"] = step.image_digest
                    cluster = step.cluster_id or self._settings.cuprum_mcp_cluster_id or "default"
                    try:
                        out = self.submit_workload(
                            caller,
                            cluster_id=cluster,
                            tool_id=step.tool_id,
                            tool_version=step.tool_version,
                            inputs=step.inputs,
                            resources=res_dict,
                            approval_id=step.approval_id,
                            idempotency_key=step.idempotency_key or f"{run_id}:{step.step_id}",
                            flags=step.flags,
                            use_cache=use_cache,
                            project_id=project_id,
                            walltime_seconds=step.walltime_seconds,
                        )
                    except Exception as exc:
                        out = {
                            "available": False,
                            "status": "FAILED",
                            "tool_id": step.tool_id,
                            "tool_version": step.tool_version,
                            "image_digest": step.image_digest,
                            "cache_hit": False,
                            "exit_code": None,
                            "artifact_sha256": None,
                            "error": str(redact_secrets(str(exc)))[:400],
                        }
                    return step.step_id, out

                if len(batch) > 1:
                    with ThreadPoolExecutor(max_workers=min(len(batch), 4)) as pool:
                        futures = [pool.submit(_exec_step, s) for s in batch]
                        batch_results = [f.result() for f in as_completed(futures)]
                else:
                    batch_results = [_exec_step(batch[0])]

                failed_any = False
                for sid, out in batch_results:
                    pending.pop(sid, None)
                    completed[sid] = out
                    self._record_provenance(
                        caller, project_id=project_id, chat_id=chat_id, step_id=sid, out=out
                    )
                    if out.get("status") not in ("OK",):
                        failed_any = True

                if failed_any:
                    overall_status = "FAILED"
                    break

            state_ptr = {
                "run_id": run_id,
                "chat_id": chat_id,
                "status": overall_status,
                "iterations": iterations,
                "max_iterations": max_iterations,
                "completed_steps": list(completed.keys()),
                "pending_steps": list(pending.keys()),
            }
            self._cache.set_json(
                self._cache.circuit_key(project_id, f"run:{run_id}"),
                state_ptr,
                ttl_seconds=self._settings.cuprum_admin_cache_ttl_seconds,
            )
            self._client.emit_event(
                "cuprum.circuit.workflow",
                {"run_id": run_id, "project_id": project_id, "status": overall_status},
            )
            return {
                "run_id": run_id,
                "project_id": project_id,
                "chat_id": chat_id,
                "status": overall_status,
                "execution_mode": mode,
                "iterations": iterations,
                "max_iterations": max_iterations,
                "steps": completed,
                "pending_steps": list(pending.keys()),
            }
        finally:
            self._cache.release_run_lease(run_id)

    def _record_provenance(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        chat_id: str,
        step_id: str,
        out: dict[str, Any],
    ) -> None:
        if self._shared_context is None:
            return
        msg = (
            f"Cuprum step={step_id} status={out.get('status')} "
            f"tool_id={out.get('tool_id')} tool_version={out.get('tool_version') or 'unknown'} "
            f"image_digest={out.get('image_digest') or 'none'} "
            f"cache_hit={bool(out.get('cache_hit'))} "
            f"exit_code={out.get('exit_code')} "
            f"artifact_sha256={out.get('artifact_sha256') or 'none'}"
        )
        with contextlib.suppress(Exception):
            self._shared_context.append_turn(
                caller,
                project_id=project_id,
                agent_id="cuprum-bridge",
                provider="cuprum",
                role="system",
                content=msg,
                chat_id=chat_id,
            )
