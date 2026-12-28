"""Unit tests for the dedicated fail-closed Cuprum MCP Bridge (`cuprum_*`)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from adapters.cuprum.cache import CuprumRedisCache
from adapters.cuprum.client import CuprumMcpClient, _parse_jsonrpc_response
from adapters.cuprum.models import (
    ALLOWED_CUPRUM_TOOLS,
    bound_and_redact,
    compute_sim_cache_key,
)
from adapters.cuprum.service import CuprumBridgeService
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, ValidationDomainError
from ecb.security.context import CallerContext

_DIGEST = "sha256:" + ("a" * 64)


class _FakeRedis:
    """In-memory Redis double verifying strict `cuprum:*` namespace isolation."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed

    def close(self) -> None:
        return None


class _FakeCuprumClient:
    """Records every upstream call so tests can assert exact arg mapping and short-circuits."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.admin_calls: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.fail_submit = False

    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        args = dict(arguments or {})
        self.calls.append((tool_name, args))
        if tool_name == "list_jobs":
            return {
                "available": True,
                "status": "OK",
                "tool": tool_name,
                "data": {
                    "jobs": [
                        {
                            "pbs_job_id": "1.cuprum-lab",
                            "raw_pbs_state": "R",
                            "normalized_state": "running",
                        },
                        {
                            "pbs_job_id": "2.cuprum-lab",
                            "raw_pbs_state": "Q",
                            "normalized_state": "pending",
                        },
                    ]
                },
            }
        if tool_name == "search_engineering_tools":
            return {
                "available": True,
                "status": "OK",
                "tool": tool_name,
                "data": {
                    "registry_loaded": True,
                    "tools": [
                        {
                            "tool_id": "devsim",
                            "name": "DEVSIM",
                            "category_id": "semiconductor_tcad",
                            "version": "2.6.0",
                            "verification_status": "verified",
                        },
                        {
                            "tool_id": "draft_sim",
                            "name": "DraftSim",
                            "category_id": "semiconductor_tcad",
                            "version": "0.1.0",
                            "verification_status": "requires_validation",
                        },
                        {
                            "tool_id": "ngspice",
                            "name": "ngspice",
                            "category_id": "ic_design",
                            "version": "44",
                            "verification_status": "verified",
                        },
                    ],
                },
            }
        if tool_name == "submit_workload":
            if self.fail_submit:
                return {"available": True, "status": "ERROR", "error": "solver diverged"}
            return {
                "available": True,
                "status": "OK",
                "tool": tool_name,
                "data": {
                    "pbs_job_id": "101.pbs",
                    "exit_code": 0,
                    "artifact_sha256": "b" * 64,
                    "token_leak_check": "sk-proj-TOPSECRET999999999",
                },
            }
        return {"available": True, "status": "OK", "tool": tool_name, "data": {"echo": args}}

    def admin_request(
        self,
        method: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.admin_calls.append((method, body, params))
        if method == "POST":
            return {
                "available": True,
                "status": "OK",
                "http_status": 201,
                "data": {"request_id": "req-123", "status": "pending"},
            }
        return {
            "available": True,
            "status": "OK",
            "http_status": 200,
            "data": {"requests": [{"request_id": "req-123", "status": "pending"}]},
        }

    def emit_event(self, subject: str, payload: dict[str, Any]) -> bool:
        self.events.append((subject, payload))
        return True


def _reader(project_id: str = "proj-1") -> CallerContext:
    return CallerContext(
        client_id="reader-bot",
        origin="http",
        roles=frozenset({Role.READER}),
        allowed_project_ids=frozenset({project_id}),
        is_admin=False,
    )


def _agent(project_id: str = "proj-1") -> CallerContext:
    return CallerContext(
        client_id="agent-bot",
        origin="http",
        roles=frozenset({Role.AGENT}),
        allowed_project_ids=frozenset({project_id}),
        is_admin=False,
    )


def test_all_11_read_tools_and_upstream_arg_mapping() -> None:
    cfg = Settings(redis_enabled=True)
    fake_redis = _FakeRedis()
    fake_client = _FakeCuprumClient()
    svc = CuprumBridgeService(
        cfg,
        client=fake_client,  # type: ignore[arg-type]
        cache=CuprumRedisCache(cfg, client=fake_redis),
    )
    ro = _reader()

    assert svc.list_clusters(ro)["status"] == "OK"
    assert svc.list_nodes(ro, "cluster-1")["status"] == "OK"
    assert svc.get_node_resources(ro, "cluster-1", "node-1")["status"] == "OK"
    assert svc.get_cluster_capacity(ro, "cluster-1")["status"] == "OK"
    assert svc.list_queues(ro, "cluster-1")["status"] == "OK"
    jobs = svc.list_jobs(ro, "cluster-1", state="RUNNING")
    assert len(jobs["data"]) == 1 and jobs["data"][0]["pbs_job_id"] == "1.cuprum-lab"
    jobs_raw_state = svc.list_jobs(ro, "cluster-1", state="Q")
    assert len(jobs_raw_state["data"]) == 1
    assert jobs_raw_state["data"][0]["pbs_job_id"] == "2.cuprum-lab"
    assert svc.get_job_status(ro, "cluster-1", "101.pbs")["status"] == "OK"
    assert svc.get_job_allocation(ro, "cluster-1", "101.pbs")["status"] == "OK"
    assert svc.get_resource_utilization(ro, "cluster-1", scope="node-1")["status"] == "OK"
    tools = svc.search_engineering_tools(
        ro, "sim", category="semiconductor_tcad", verified_only=True
    )
    assert [t["tool_id"] for t in tools["data"]] == ["devsim"]
    assert tools["cache_hit"] is False
    # Second identical search hits isolated cuprum:tool:* cache
    tools_cached = svc.search_engineering_tools(
        ro, "sim", category="semiconductor_tcad", verified_only=True
    )
    assert tools_cached["cache_hit"] is True
    assert svc.get_execution_provenance(ro, "wl-9")["status"] == "OK"

    # Confirm exact upstream parameter mapping
    call_map = {name: args for name, args in fake_client.calls}
    assert call_map["get_node_resources"] == {"node_id": "node-1"}
    assert call_map["list_queues"] == {}
    assert call_map["get_job_status"] == {"pbs_job_id": "101.pbs"}
    assert call_map["get_job_allocation"] == {"pbs_job_id": "101.pbs"}
    assert call_map["get_resource_utilization"] == {"scope_id": "node-1"}
    assert call_map["get_execution_provenance"] == {"workload_id": "wl-9"}
    # Search cache keys stay colon-free inside the key segment (Rust validate_key_part compatible)
    for k in fake_redis.store:
        if k.startswith("cuprum:tool:catalog:"):
            assert ":" not in k.removeprefix("cuprum:tool:catalog:")
    assert len(ALLOWED_CUPRUM_TOOLS) == 13


def test_rbac_blocks_reader_and_enforces_approval_and_idempotency() -> None:
    cfg = Settings(redis_enabled=True)
    fake_client = _FakeCuprumClient()
    svc = CuprumBridgeService(
        cfg,
        client=fake_client,  # type: ignore[arg-type]
        cache=CuprumRedisCache(cfg, client=_FakeRedis()),
    )
    ro = _reader()
    wr = _agent()

    # READER denied on mutations, privileged request, and orchestration
    with pytest.raises(AuthorizationError):
        svc.request_service(
            ro,
            tool_id="devsim",
            action="install",
            project_id="proj-1",
            requested_resources={"cpu_cores": 4},
            reason="need TCAD",
        )
    with pytest.raises(AuthorizationError):
        svc.submit_workload(
            ro,
            cluster_id="c1",
            tool_id="devsim",
            inputs={},
            resources={"cpu_cores": 2, "memory_bytes": 1024 * 1024 * 512, "image_digest": _DIGEST},
            approval_id="app-1",
            idempotency_key="idem-1",
        )
    with pytest.raises(AuthorizationError):
        svc.cancel_workload(ro, cluster_id="c1", job_id="1.pbs", approval_id="app-1")
    with pytest.raises(AuthorizationError):
        svc.orchestrate_workflow(
            ro,
            project_id="proj-1",
            chat_id="chat_1234567890abcdef",
            dag_steps=[{"step_id": "s1", "tool_id": "devsim"}],
        )

    # Mandatory approval_id + idempotency_key + pinned digest enforced fail-closed
    res_ok = {"cpu_cores": 2, "memory_bytes": 1024 * 1024 * 512, "image_digest": _DIGEST}
    with pytest.raises(ValidationDomainError, match="approval_id"):
        svc.submit_workload(
            wr, cluster_id="c1", tool_id="devsim", inputs={}, resources=res_ok,
            approval_id="", idempotency_key="idem-1",
        )
    with pytest.raises(ValidationDomainError, match="idempotency_key"):
        svc.submit_workload(
            wr, cluster_id="c1", tool_id="devsim", inputs={}, resources=res_ok,
            approval_id="app-1", idempotency_key="  ",
        )
    with pytest.raises(ValidationDomainError, match="sha256"):
        svc.submit_workload(
            wr,
            cluster_id="c1",
            tool_id="devsim",
            inputs={},
            resources={"cpu_cores": 2, "memory_bytes": 1024 * 1024 * 512, "image_digest": "latest"},
            approval_id="app-1",
            idempotency_key="idem-1",
        )
    with pytest.raises(ValidationDomainError, match="approval_id"):
        svc.cancel_workload(wr, cluster_id="c1", job_id="1.pbs", approval_id="")

    # Admin Panel governance request succeeds for writer and caches under cuprum:admin:*
    req = svc.request_service(
        wr,
        tool_id="devsim",
        action="install",
        project_id="proj-1",
        requested_resources={"cpu_cores": 4, "api_key": "sk-proj-HIDDENSECRET123456"},
        reason="run simulation",
    )
    assert req["request_id"] == "req-123"
    assert req["status"] == "pending"
    assert "sk-proj-" not in json.dumps(fake_client.admin_calls)
    assert svc.list_service_requests(ro, status="pending", source="circuit")["status"] == "OK"


def test_redis_namespace_isolation_and_sim_cache_short_circuit() -> None:
    cfg = Settings(redis_enabled=True)
    fake_redis = _FakeRedis()
    # Seed CIRCUIT-owned key and verify Cuprum bridge never touches or overwrites it
    fake_redis.store["circuit:awareness:proj-1:presence:a"] = '{"online": true}'
    cache = CuprumRedisCache(cfg, client=fake_redis)
    with pytest.raises(ValueError, match="Namespace isolation violation"):
        cache.get_json("circuit:awareness:proj-1:presence:a")
    with pytest.raises(ValueError, match="Namespace isolation violation"):
        cache.set_json("circuit:awareness:proj-1:presence:a", {"bad": True}, ttl_seconds=60)

    fake_client = _FakeCuprumClient()
    svc = CuprumBridgeService(
        cfg,
        client=fake_client,  # type: ignore[arg-type]
        cache=cache,
    )
    wr = _agent()
    res = {"cpu_cores": 2, "memory_bytes": 1024 * 1024 * 512, "image_digest": _DIGEST}
    inputs = {"vg_max": 1.2, "vd": 0.5}

    # First submission misses cache -> calls upstream once
    first = svc.submit_workload(
        wr,
        cluster_id="c1",
        tool_id="devsim",
        tool_version="2.6",
        inputs=inputs,
        flags={"mesh": "fine"},
        resources=res,
        approval_id="app-1",
        idempotency_key="idem-1",
        project_id="proj-1",
    )
    assert first["cache_hit"] is False
    assert first["sha256"] == compute_sim_cache_key(
        tool_id="devsim",
        tool_version="2.6",
        image_digest=_DIGEST,
        inputs=inputs,
        flags={"mesh": "fine"},
    )
    assert len([c for c in fake_client.calls if c[0] == "submit_workload"]) == 1

    # Second submission with same canonical inputs/flags hits cuprum:sim:<sha256> and short-circuits
    second = svc.submit_workload(
        wr,
        cluster_id="c1",
        tool_id="devsim",
        tool_version="2.6",
        inputs={"vd": 0.5, "vg_max": 1.2},  # different key order -> same hash!
        flags={"mesh": "fine"},
        resources=res,
        approval_id="app-2",
        idempotency_key="idem-2",
        project_id="proj-1",
    )
    assert second["cache_hit"] is True
    assert second["sha256"] == first["sha256"]
    assert len([c for c in fake_client.calls if c[0] == "submit_workload"]) == 1

    # Every key written by bridge starts with `cuprum:` and CIRCUIT key is untouched
    for k in fake_redis.store:
        assert k.startswith(("cuprum:", "circuit:awareness:"))
    assert fake_redis.store["circuit:awareness:proj-1:presence:a"] == '{"online": true}'


def test_secret_redaction_output_bounding_and_offline_degradation() -> None:
    huge = {"log": "x" * 20000, "secret": "sk-proj-TOPSECRET1234567890"}
    bounded = bound_and_redact(huge, max_bytes=1024)
    assert bounded["truncated"] is True
    assert bounded["original_bytes"] > 1024
    assert "sk-proj-" not in json.dumps(bounded)

    # Parse Content-Length framed JSON-RPC cleanly and reject mismatched/truncated frames
    body = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"ok": True}})
    framed = f"Content-Length: {len(body)}\r\n\r\n{body}"
    assert _parse_jsonrpc_response(framed, expected_id=2)["result"] == {"ok": True}
    with pytest.raises(RuntimeError, match="matching id=99"):
        _parse_jsonrpc_response(framed, expected_id=99)
    with pytest.raises(RuntimeError, match="Truncated Content-Length"):
        _parse_jsonrpc_response(f"Content-Length: {len(body) + 10}\r\n\r\n{body}", expected_id=2)

    # Non-zero cuprum_mcp exit code must never be reported as OK even with valid JSON stdout
    import subprocess as _sp
    from unittest.mock import patch as _patch

    cfg_ok_bin = Settings(
        redis_enabled=False,
        cuprum_enabled=True,
        cuprum_mcp_bin="cuprum_mcp",
        cuprum_mcp_db_path="/tmp/test.db",
        cuprum_mcp_cluster_id="00000000-0000-0000-0000-000000000001",
        cuprum_mcp_client_id="00000000-0000-0000-0000-000000000002",
    )
    fake_proc = _sp.CompletedProcess(
        args=["cuprum_mcp"],
        returncode=2,
        stdout=json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"content": []}}) + "\n",
        stderr="fatal sqlite corruption",
    )
    with _patch("adapters.cuprum.client.subprocess.run", return_value=fake_proc):
        nz = CuprumMcpClient(cfg_ok_bin).call_tool("list_clusters", {})
    assert nz["status"] == "DEGRADED_UNAVAILABLE"
    assert nz["available"] is False
    assert "non-zero code 2" in nz["reason"]

    # Offline degradation when cuprum_mcp / Admin Panel / Metrics / Redis / NATS are down
    cfg = Settings(
        redis_enabled=False,
        cuprum_enabled=True,
        cuprum_mcp_db_path="",
        cuprum_admin_url="http://127.0.0.1:19999/api/admin/requests",
        cuprum_metrics_url="http://127.0.0.1:19998/metrics",
        cuprum_timeout_seconds=0.3,
    )
    client = CuprumMcpClient(cfg)
    svc = CuprumBridgeService(cfg, client=client, cache=CuprumRedisCache(cfg))
    ro = _reader()
    r1 = svc.list_clusters(ro)
    assert r1["available"] is False and r1["status"] == "DEGRADED_UNAVAILABLE"
    r2 = svc.list_service_requests(ro)
    assert r2["available"] is False and r2["status"] == "DEGRADED_UNAVAILABLE"
    r3 = client.fetch_metrics()
    assert r3["available"] is False and r3["status"] == "DEGRADED_UNAVAILABLE"
    # Offline NATS returns False; live loopback TCP receiver gets redacted PUB frame
    assert client.emit_event("cuprum.jobs.submitted", {"a": 1}) is False

    import socket as _sock
    import threading as _thr

    received: list[bytes] = []
    srv = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv_port = srv.getsockname()[1]

    def _accept() -> None:
        conn, _ = srv.accept()
        with conn:
            conn.settimeout(2.0)
            conn.sendall(b'INFO {"server_id":"test"}\r\n')
            data = conn.recv(4096)
            received.append(data)
            conn.sendall(b"PONG\r\n")

    t = _thr.Thread(target=_accept, daemon=True)
    t.start()
    try:
        nats_cfg = cfg.model_copy(
            update={
                "cuprum_nats_enabled": True,
                "cuprum_nats_url": f"nats://127.0.0.1:{srv_port}",
            }
        )
        nats_client = CuprumMcpClient(nats_cfg)
        assert nats_client.emit_event("evil.subject", {"a": 1}) is False
        assert (
            nats_client.emit_event(
                "cuprum.jobs.submitted",
                {"job": "1.pbs", "api_key": "sk-proj-NATSECRET1234567890"},
            )
            is True
        )
        t.join(timeout=2.0)
    finally:
        srv.close()
    assert received, "Expected TCP PUB frame from emit_event"
    wire = received[0].decode("utf-8")
    assert "PUB cuprum.jobs.submitted " in wire
    assert "sk-proj-" not in wire
    # Non-loopback NATS rejected
    bad_nats = CuprumMcpClient(
        cfg.model_copy(
            update={
                "cuprum_nats_enabled": True,
                "cuprum_nats_url": "nats://example.com:4222",
            }
        )
    )
    assert bad_nats.emit_event("cuprum.jobs.submitted", {"a": 1}) is False


def test_orchestrate_workflow_parallel_max_iterations_and_failed_halt() -> None:
    cfg = Settings(redis_enabled=True)
    fake_client = _FakeCuprumClient()
    fake_redis = _FakeRedis()
    svc = CuprumBridgeService(
        cfg,
        client=fake_client,  # type: ignore[arg-type]
        cache=CuprumRedisCache(cfg, client=fake_redis),
    )
    wr = _agent()
    base_res = {"cpu_cores": 2, "memory_bytes": 1024 * 1024 * 512}
    steps = [
        {
            "step_id": "s1",
            "tool_id": "devsim",
            "image_digest": _DIGEST,
            "resources": base_res,
            "approval_id": "a1",
            "inputs": {"v": 1},
        },
        {
            "step_id": "s2",
            "tool_id": "ngspice",
            "image_digest": _DIGEST,
            "resources": base_res,
            "approval_id": "a2",
            "inputs": {"v": 2},
        },
    ]

    # Parallel executes both independent branches in 1 iteration
    par = svc.orchestrate_workflow(
        wr,
        project_id="proj-1",
        chat_id="chat_abcdef1234567890ab",
        dag_steps=steps,
        execution_mode="parallel",
        max_iterations=5,
    )
    assert par["status"] == "COMPLETE"
    assert par["iterations"] == 1
    assert set(par["steps"].keys()) == {"s1", "s2"}

    # max_iterations=1 halts sequential 2-step DAG explicitly
    capped = svc.orchestrate_workflow(
        wr,
        project_id="proj-1",
        chat_id="chat_abcdef1234567890ab",
        dag_steps=[
            {**steps[0], "step_id": "seq1", "inputs": {"k": 10}},
            {**steps[1], "step_id": "seq2", "inputs": {"k": 20}},
        ],
        execution_mode="sequential",
        max_iterations=1,
        use_cache=False,
    )
    assert capped["status"] == "MAX_ITERATIONS"
    assert capped["pending_steps"] == ["seq2"]

    # FAILED step halts loop without fabricating downstream output
    fake_client.fail_submit = True
    failed = svc.orchestrate_workflow(
        wr,
        project_id="proj-1",
        chat_id="chat_abcdef1234567890ab",
        dag_steps=[
            {**steps[0], "step_id": "f1", "inputs": {"k": 99}},
            {**steps[1], "step_id": "f2", "inputs": {"k": 100}},
        ],
        execution_mode="sequential",
        use_cache=False,
    )
    assert failed["status"] == "FAILED"
    assert "f2" in failed["pending_steps"]
