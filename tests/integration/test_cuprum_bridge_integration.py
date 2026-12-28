"""Integration tests wiring Cuprum MCP Bridge into ServiceContainer & shared window."""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from adapters.cuprum.cache import CuprumRedisCache
from adapters.cuprum.service import CuprumBridgeService
from apps.mcp.server import create_mcp_server
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.models import ProjectCreate
from ecb.security.context import CallerContext
from ecb.services.container import build_container

_DIGEST = "sha256:" + ("c" * 64)


class _StubClient:
    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return {
            "available": True,
            "status": "OK",
            "tool": tool_name,
            "data": {
                "pbs_job_id": "555.pbs",
                "exit_code": 0,
                "artifact_sha256": "d" * 64,
            },
        }

    def admin_request(self, method: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "available": True,
            "status": "OK",
            "data": {"request_id": "r1", "status": "pending"},
        }

    def emit_event(self, subject: str, payload: dict[str, Any]) -> bool:
        return False


@pytest.mark.surrealdb
@pytest.mark.asyncio
async def test_mcp_exposes_all_16_cuprum_tools_and_logs_provenance(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    cfg = surreal_settings.model_copy(update={"redis_enabled": False})
    svc = build_container(cfg)
    svc.cuprum = CuprumBridgeService(
        cfg,
        client=_StubClient(),  # type: ignore[arg-type]
        cache=CuprumRedisCache(cfg),
        shared_context=svc.shared_context,
        orchestrator=svc.orchestrator,
    )
    try:
        server = create_mcp_server(svc)
        tools = await server.list_tools()
        names = {t.name for t in tools}
        expected_16 = {
            "cuprum_list_clusters",
            "cuprum_list_nodes",
            "cuprum_get_node_resources",
            "cuprum_get_cluster_capacity",
            "cuprum_list_queues",
            "cuprum_list_jobs",
            "cuprum_get_job_status",
            "cuprum_get_job_allocation",
            "cuprum_get_resource_utilization",
            "cuprum_search_engineering_tools",
            "cuprum_get_execution_provenance",
            "cuprum_request_service",
            "cuprum_list_service_requests",
            "cuprum_submit_workload",
            "cuprum_cancel_workload",
            "cuprum_orchestrate_workflow",
        }
        assert expected_16.issubset(names)
        assert len(names) == 91

        p = svc.projects.register(admin_caller, ProjectCreate(slug="cup-int", name="Cuprum Int"))
        agent = CallerContext(
            client_id="adk-agent",
            origin="http",
            roles=frozenset({Role.AGENT}),
            allowed_project_ids=frozenset({p.id}),
        )
        cw = svc.web_chats.connect_web(agent, project_id=p.id, title="Cuprum workflow")
        cid = cw["chat_id"]

        res = svc.cuprum.orchestrate_workflow(
            agent,
            project_id=p.id,
            chat_id=cid,
            dag_steps=[
                {
                    "step_id": "tcad-1",
                    "tool_id": "devsim",
                    "tool_version": "2.6.0",
                    "image_digest": _DIGEST,
                    "resources": {"cpu_cores": 2, "memory_bytes": 1024 * 1024 * 512},
                    "approval_id": "appr-1",
                    "inputs": {"vgs": 1.0},
                }
            ],
        )
        assert res["status"] == "COMPLETE"
        rec = svc.web_chats.retrieve_chat(agent, chat_id=cid)
        log_text = " ".join(t["content"] for t in rec["turns"])
        assert "tool_id=devsim" in log_text
        assert "tool_version=2.6.0" in log_text
        assert f"image_digest={_DIGEST}" in log_text
        assert "artifact_sha256=" + ("d" * 64) in log_text
        assert "exit_code=0" in log_text
        assert "cache_hit=False" in log_text
    finally:
        svc.close()


def test_live_cuprum_mcp_binary_smoke(tmp_path: Any) -> None:
    """Real cross-process test against the compiled `cuprum_mcp` binary (no mocks)."""
    import json
    import os
    import sqlite3
    import subprocess
    import uuid
    from pathlib import Path

    env_bin = os.environ.get("ECB_CUPRUM_MCP_BIN", "").strip()
    bin_path = env_bin or shutil.which("cuprum_mcp") or ""
    live_required = os.environ.get("ECB_CUPRUM_LIVE_REQUIRED", "").strip() == "1"
    if not bin_path or not Path(bin_path).is_file():
        if live_required:
            pytest.fail(
                "ECB_CUPRUM_LIVE_REQUIRED=1 but cuprum_mcp binary not found "
                f"(ECB_CUPRUM_MCP_BIN={env_bin!r})."
            )
        pytest.skip("cuprum_mcp binary not installed locally (set ECB_CUPRUM_MCP_BIN to run).")

    db_path = tmp_path / "cuprum_live.db"
    cluster_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())
    reg_path = os.environ.get("ECB_CUPRUM_MCP_REGISTRY_PATH", "").strip()

    # Run real SQLite migrations via ping
    init_proc = subprocess.run(
        [
            bin_path,
            "--db",
            str(db_path),
            "--cluster-id",
            cluster_id,
            "--client-id",
            client_id,
            "--mock-openpbs",
        ],
        input='{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert '"result"' in init_proc.stdout

    now = "2026-12-28T21:00:00Z"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO clusters (cluster_id, cluster_name, ca_fingerprint_sha256, created_at) "
            "VALUES (?, ?, ?, ?)",
            (cluster_id, "ci-live", "sha256:" + "0" * 64, now),
        )
        conn.execute(
            "INSERT INTO mcp_clients "
            "(client_id, actor, scope, allowed_clusters_json, "
            "revoked_at, revocation_reason, created_at) "
            "VALUES (?, ?, ?, ?, NULL, NULL, ?)",
            (client_id, "circuit_ci", "read_only", json.dumps([cluster_id]), now),
        )
        conn.commit()
    finally:
        conn.close()

    cfg = Settings(
        redis_enabled=False,
        cuprum_enabled=True,
        cuprum_mcp_bin=bin_path,
        cuprum_mcp_db_path=str(db_path),
        cuprum_mcp_cluster_id=cluster_id,
        cuprum_mcp_client_id=client_id,
        cuprum_mcp_registry_path=reg_path,
        cuprum_mcp_mock_openpbs=True,
        cuprum_timeout_seconds=10.0,
    )
    svc = CuprumBridgeService(cfg)
    caller = CallerContext(
        client_id="circuit-ci-reader",
        origin="test",
        roles=frozenset({Role.READER}),
        allowed_project_ids=frozenset({"ci-proj"}),
    )
    clusters = svc.list_clusters(caller)
    assert clusters["status"] == "OK"
    assert any(c["cluster_id"] == cluster_id for c in clusters["data"]["clusters"])
    queues = svc.list_queues(caller, cluster_id)
    assert queues["status"] == "OK"
    cap = svc.get_cluster_capacity(caller, cluster_id)
    assert cap["status"] == "OK"
    if reg_path and Path(reg_path).is_file():
        all_spice = svc.search_engineering_tools(caller, "spice")
        assert all_spice["status"] == "OK" and len(all_spice["data"]) > 0
        cat_spice = svc.search_engineering_tools(caller, "spice", category="ic_design")
        assert cat_spice["status"] == "OK" and len(cat_spice["data"]) > 0
        ver_spice = svc.search_engineering_tools(caller, "spice", verified_only=True)
        assert ver_spice["status"] == "OK"
