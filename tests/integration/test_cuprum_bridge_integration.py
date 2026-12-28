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

pytestmark = [pytest.mark.surrealdb]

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


@pytest.mark.skipif(
    shutil.which("cuprum_mcp") is None,
    reason="cuprum_mcp binary not installed locally (live HPC test NOT TESTED)",
)
def test_live_cuprum_mcp_binary_smoke() -> None:
    pytest.skip("Requires configured ECB_CUPRUM_MCP_DB_PATH, CLUSTER_ID, and CLIENT_ID.")
