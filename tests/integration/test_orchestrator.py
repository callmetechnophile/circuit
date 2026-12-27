"""Integration tests for general all-project autonomous multi-account orchestrator."""

from __future__ import annotations

import pytest

from ecb.awareness.models import AgentRegisterInput
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, ValidationDomainError
from ecb.domain.models import ProjectCreate
from ecb.security.context import CallerContext
from ecb.services.container import build_container
from ecb.tunnel.models import CreateSessionInput

pytestmark = [pytest.mark.surrealdb]


def _agent(client_id: str, project_id: str, role: Role = Role.AGENT) -> CallerContext:
    return CallerContext(
        client_id=client_id,
        origin="http",
        roles=frozenset({role}),
        allowed_project_ids=frozenset({project_id}),
        is_admin=False,
    )


def _redis_up() -> bool:
    coord = RedisCoordinator(Settings(redis_socket_timeout_seconds=0.5))
    try:
        return bool(coord.health().get("available"))
    finally:
        coord.close()


def test_orchestrator_preflight_assign_work_idle_and_sequential_loop(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    redis_ok = _redis_up()
    cfg = surreal_settings.model_copy(
        update={
            "redis_enabled": redis_ok,
            "github_freshness_max_age_seconds": 86400 * 3650,
        }
    )
    svc = build_container(cfg)
    try:
        p = svc.projects.register(
            admin_caller, ProjectCreate(slug="orch-seq", name="Orchestrator Sequential")
        )
        p_other = svc.projects.register(
            admin_caller, ProjectCreate(slug="orch-iso", name="Other")
        )
        acct_a = _agent("acct-a", p.id)
        acct_b = _agent("acct-b", p.id)
        acct_idle = _agent("acct-idle", p.id)
        reader = _agent("viewer-ro", p.id, role=Role.READER)
        outsider = _agent("outsider", p_other.id)

        # Register live accounts across both tunnel_sessions and awareness
        svc.tunnel.create_session(
            acct_a, CreateSessionInput(project_id=p.id, client_type="openai", transport="http")
        )
        svc.awareness.register_agent(
            acct_b,
            AgentRegisterInput(
                project_id=p.id,
                agent_id="acct-b",
                display_name="Account B",
                provider="anthropic",
                transport="http",
                roles=["worker"],
            ),
        )
        svc.awareness.register_agent(
            acct_idle,
            AgentRegisterInput(
                project_id=p.id,
                agent_id="acct-idle",
                display_name="Idle Account",
                provider="google",
                transport="http",
                roles=["idle-candidate"],
            ),
        )

        # 1. Preflight checks accounts + real SurrealDB + Redis and gates on AWAITING_ASSIGNMENTS
        started = svc.orchestrator.start(
            acct_a,
            project_id=p.id,
            title="Generic project run",
            include_github=False,
        )
        cid = started["chat_id"]
        assert started["status"] == "AWAITING_ASSIGNMENTS"
        assert started["databases"]["surrealdb"]["connected"] is True
        assert "available" in started["databases"]["redis"]
        discovered = {a["account_id"] for a in started["connected_accounts"]}
        assert {"acct-a", "acct-b", "acct-idle"}.issubset(discovered)
        assert "Assign each connected account" in started["ask_user_prompt"]

        # retrieve_chat directive reflects AWAITING_ASSIGNMENTS gate
        ret_gate = svc.web_chats.retrieve_chat(acct_a, chat_id=cid)
        assert "ORCHESTRATOR GATE" in ret_gate["autonomous_directive"]

        # Tick before assignment MUST ask user (hard gate)
        assert svc.orchestrator.tick(acct_a, chat_id=cid)["action"] == "ASK_USER"

        # Invalid assignment rejected
        with pytest.raises(ValidationDomainError):
            svc.orchestrator.assign(
                acct_a, chat_id=cid, assignments={"acct-a": {"mode": "work", "job": ""}}
            )

        # 2. User assigns A=work, B=work, C=idle (sequential default)
        assigned = svc.orchestrator.assign(
            acct_a,
            chat_id=cid,
            assignments={
                "acct-a": {"mode": "work", "job": "Draft architecture spec"},
                "acct-b": {"mode": "work", "job": "Implement and verify module"},
                "acct-idle": {"mode": "idle"},
            },
            execution_mode="sequential",
        )
        assert assigned["status"] == "RUNNING"
        assert assigned["ready_accounts"] == ["acct-a"]
        assert assigned["waiting_accounts"] == ["acct-b"]
        assert assigned["idle_accounts"] == ["acct-idle"]

        # 3. Idle stays idle; B waits on A; A claims lease and duplicate claim is blocked
        assert svc.orchestrator.tick(acct_idle, chat_id=cid)["action"] == "STAY_IDLE"
        wait_b = svc.orchestrator.tick(acct_b, chat_id=cid)
        assert wait_b["action"] == "WAIT"
        assert wait_b["waiting_for"] == ["acct-a"]

        exec_a = svc.orchestrator.tick(acct_a, chat_id=cid)
        assert exec_a["action"] == "EXECUTE_JOB"
        assert exec_a["job"] == "Draft architecture spec"
        dup_a = svc.orchestrator.tick(acct_a, chat_id=cid)
        assert dup_a["action"] == "ALREADY_IN_PROGRESS"

        # Authorization checks
        with pytest.raises(AuthorizationError):
            svc.orchestrator.start(reader, project_id=p.id, include_github=False)
        with pytest.raises(AuthorizationError):
            svc.orchestrator.tick(outsider, chat_id=cid)

        # 4. A completes (with secret redacted) -> unlocks B -> B executes & completes -> COMPLETE
        done_a = svc.orchestrator.complete(
            acct_a,
            chat_id=cid,
            agent_id="acct-a",
            content="Spec done (avoid sk-proj-SECRETTOKEN999999).",
            status="DONE",
        )
        assert done_a["orchestrator_status"] == "RUNNING"
        assert done_a["unlocked_accounts"] == ["acct-b"]

        exec_b = svc.orchestrator.tick(acct_b, chat_id=cid)
        assert exec_b["action"] == "EXECUTE_JOB"
        upstream = " ".join(u["content"] for u in exec_b["upstream_outputs"])
        assert "Spec done" in upstream
        assert "sk-proj-" not in upstream
        assert "[REDACTED]" in upstream

        done_b = svc.orchestrator.complete(
            acct_b,
            chat_id=cid,
            agent_id="acct-b",
            content="Implementation verified.",
            status="DONE",
        )
        assert done_b["orchestrator_status"] == "COMPLETE"
        assert svc.orchestrator.tick(acct_a, chat_id=cid)["action"] == "COMPLETE"
    finally:
        svc.close()


def test_orchestrator_parallel_mode_and_failed_job_halts(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    cfg = surreal_settings.model_copy(update={"redis_enabled": False})
    svc = build_container(cfg)
    try:
        p = svc.projects.register(
            admin_caller, ProjectCreate(slug="orch-par", name="Orchestrator Parallel")
        )
        a = _agent("worker-1", p.id)
        b = _agent("worker-2", p.id)
        cid = svc.orchestrator.start(a, project_id=p.id, include_github=False)["chat_id"]

        res = svc.orchestrator.assign(
            a,
            chat_id=cid,
            assignments={
                "worker-1": {"mode": "work", "job": "Job 1"},
                "worker-2": {"mode": "work", "job": "Job 2"},
            },
            execution_mode="parallel",
        )
        assert set(res["ready_accounts"]) == {"worker-1", "worker-2"}
        assert svc.orchestrator.tick(a, chat_id=cid)["action"] == "EXECUTE_JOB"
        assert svc.orchestrator.tick(b, chat_id=cid)["action"] == "EXECUTE_JOB"

        fail = svc.orchestrator.complete(
            a,
            chat_id=cid,
            agent_id="worker-1",
            content="Build failed.",
            status="FAILED",
            error="exit code 1",
        )
        assert fail["orchestrator_status"] == "HALTED_FAILED"
        assert svc.orchestrator.tick(b, chat_id=cid)["action"] == "HALTED_FAILED"
    finally:
        svc.close()
