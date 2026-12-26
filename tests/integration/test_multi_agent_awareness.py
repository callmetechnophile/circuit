"""Integration tests for Multi-Agent Awareness Layer V0.1 (SurrealDB + live Redis)."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from ecb.awareness.models import (
    AgentRegisterInput,
    AgentStatus,
    FindingPublishInput,
    ProgressPublishInput,
)
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.awareness.service import AwarenessService
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, DomainError
from ecb.domain.models import ProjectCreate
from ecb.security.context import CallerContext
from ecb.services.container import build_container

pytestmark = [pytest.mark.surrealdb]


def _make_agent(client_id: str, project_id: str) -> CallerContext:
    return CallerContext(
        client_id=client_id,
        origin="http" if "web" in client_id else "stdio",
        roles=frozenset({Role.AGENT}),
        allowed_project_ids=frozenset({project_id}),
        is_admin=False,
    )


def _redis_available() -> bool:
    coord = RedisCoordinator(Settings(redis_socket_timeout_seconds=0.5))
    try:
        return bool(coord.health().get("available"))
    finally:
        coord.close()


def test_awareness_multi_agent_snapshot_conflicts_isolation_and_redaction(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    cfg = surreal_settings.model_copy(
        update={
            "redis_enabled": _redis_available(),
            "awareness_presence_ttl_seconds": 5,
            "awareness_max_payload_bytes": 4096,
        }
    )
    svc = build_container(cfg)
    try:
        p1 = svc.projects.register(admin_caller, ProjectCreate(slug="aw-p1", name="Awareness P1"))
        p2 = svc.projects.register(admin_caller, ProjectCreate(slug="aw-p2", name="Awareness P2"))
        web = _make_agent("chatgpt-web", p1.id)
        ide = _make_agent("antigravity-local", p1.id)
        outsider = _make_agent("other-proj-agent", p2.id)
        reader = CallerContext(
            client_id="viewer",
            origin="http",
            roles=frozenset({Role.READER}),
            allowed_project_ids=frozenset({p1.id}),
        )

        # 1. Two distinct clients register separate project-scoped agent identities
        r_web = svc.awareness.register_agent(
            web,
            AgentRegisterInput(
                project_id=p1.id,
                agent_id="planner-web",
                display_name="ChatGPT Planner",
                provider="openai",
                model_label="gpt-5",
                role="planner",
                capabilities=["spec", "review"],
                session_id="sess-web-1",
            ),
        )
        r_ide = svc.awareness.register_agent(
            ide,
            AgentRegisterInput(
                project_id=p1.id,
                agent_id="builder-ide",
                display_name="Antigravity Builder",
                provider="google",
                role="implementer",
                capabilities=["code", "test"],
                session_id="sess-ide-1",
            ),
        )
        assert r_web["agent"]["trust_label"] == "self_reported_metadata"
        assert r_ide["agent"]["agent_id"] == "builder-ide"

        # 2. Progress updates (with secret redaction + idempotency!)
        prog = svc.awareness.publish_progress(
            ide,
            ProgressPublishInput(
                project_id=p1.id,
                agent_id="builder-ide",
                status=AgentStatus.WORKING,
                task_id="task-awareness-1",
                summary="Implementing relay with token sk-proj-SHOULDNOTPERSIST123456",
                current_activity="writing service",
                blocker="waiting for Redis check",
                artifacts=["ecb/awareness/service.py"],
                idempotency_key="prog-1",
            ),
        )
        assert prog["duplicate"] is False
        assert "sk-proj-" not in prog["progress"]["summary"]
        assert "[REDACTED]" in prog["progress"]["summary"]
        assert prog["progress"]["trust_label"] == "self_reported"

        dup = svc.awareness.publish_progress(
            ide,
            ProgressPublishInput(
                project_id=p1.id,
                agent_id="builder-ide",
                status=AgentStatus.WORKING,
                task_id="task-awareness-1",
                summary="duplicate send",
                idempotency_key="prog-1",
            ),
        )
        assert dup["duplicate"] is True
        assert dup["event"]["event_id"] == prog["event"]["event_id"]

        # 3. Conflicting findings preserve BOTH authors, evidence & timestamps
        f1 = svc.awareness.publish_finding(
            web,
            FindingPublishInput(
                project_id=p1.id,
                agent_id="planner-web",
                topic="redis-trim-policy",
                summary="Use maxlen=5000",
                evidence_refs=["spec:v0.1"],
            ),
        )
        f2 = svc.awareness.publish_finding(
            ide,
            FindingPublishInput(
                project_id=p1.id,
                agent_id="builder-ide",
                topic="redis-trim-policy",
                summary="Use maxlen=10000",
                evidence_refs=["benchmark:run1"],
            ),
        )
        assert f1["finding"]["finding_id"] != f2["finding"]["finding_id"]

        # 4. Consolidated snapshot exposes peers, tasks, blockers & conflicting findings
        snap = svc.awareness.get_snapshot(web, p1.id)
        assert len(snap["agents"]) == 2
        assert len(snap["active_tasks"]) == 1
        assert snap["active_tasks"][0]["task_id"] == "task-awareness-1"
        assert len(snap["blockers"]) == 1
        assert len(snap["recent_findings"]) == 2
        authors = {f["author_agent_id"] for f in snap["recent_findings"]}
        assert authors == {"planner-web", "builder-ide"}
        assert snap["cursor"] >= 5

        # 5. Replay from cursor + idempotent duplicate suppression
        first_replay = svc.awareness.replay_events(web, p1.id, after_cursor=0, limit=50)
        assert first_replay["count"] >= 5
        first_ids = [e["event_id"] for e in first_replay["events"]]
        seqs = [e["sequence_number"] for e in first_replay["events"]]
        assert seqs == sorted(seqs)
        deduped = svc.awareness.replay_events(
            web, p1.id, after_cursor=0, limit=50, seen_event_ids=first_ids[:2]
        )
        assert deduped["suppressed_duplicates"] == 2
        assert deduped["count"] == first_replay["count"] - 2

        # 6. Project isolation, RBAC & ownership protection
        with pytest.raises(AuthorizationError):
            svc.awareness.get_snapshot(outsider, p1.id)
        with pytest.raises(AuthorizationError):
            svc.awareness.replay_events(outsider, p1.id)
        with pytest.raises(AuthorizationError):
            svc.awareness.publish_progress(
                reader,
                ProgressPublishInput(
                    project_id=p1.id, agent_id="builder-ide", status=AgentStatus.IDLE
                ),
            )
        with pytest.raises(AuthorizationError):
            svc.awareness.publish_progress(
                web,
                ProgressPublishInput(
                    project_id=p1.id, agent_id="builder-ide", status=AgentStatus.COMPLETED
                ),
            )

        # 7. Payload size guard
        with pytest.raises(DomainError) as exc_info:
            svc.awareness.publish_finding(
                ide,
                FindingPublishInput(
                    project_id=p1.id,
                    agent_id="builder-ide",
                    topic="huge",
                    summary="x" * 1900,
                    evidence_refs=["e" * 3000],
                ),
            )
        assert exc_info.value.code == "PAYLOAD_TOO_LARGE"
    finally:
        svc.close()


def test_awareness_redis_outage_recovery_and_stale_presence_never_mutates_task(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    """Prove outage writes persist in SurrealDB, relay catches up, and stale TTL != failure."""
    down_cfg = surreal_settings.model_copy(
        update={
            "redis_enabled": True,
            "redis_url": "redis://127.0.0.1:6398/0",  # guaranteed unreachable
            "redis_socket_timeout_seconds": 0.1,
            "awareness_presence_ttl_seconds": 5,
        }
    )
    svc = build_container(down_cfg)
    try:
        p = svc.projects.register(admin_caller, ProjectCreate(slug="aw-out", name="Awareness Out"))
        ide = _make_agent("antigravity-local", p.id)
        svc.awareness.register_agent(
            ide,
            AgentRegisterInput(
                project_id=p.id, agent_id="ide-worker", display_name="IDE Worker"
            ),
        )
        # Write progress during Redis outage -> durable in SurrealDB, unrelayed in outbox
        pub = svc.awareness.publish_progress(
            ide,
            ProgressPublishInput(
                project_id=p.id,
                agent_id="ide-worker",
                status=AgentStatus.WORKING,
                task_id="durable-task-1",
                summary="saved while Redis was down",
            ),
        )
        assert pub["event"]["relayed_to_redis"] is False
        assert pub["event"]["last_relay_error"] == "redis_unavailable"

        # Replay automatically falls back to SurrealDB without losing events
        replayed = svc.awareness.replay_events(ide, p.id, after_cursor=0)
        assert replayed["source"] == "surrealdb_fallback"
        assert replayed["count"] == 2

        # Simulate Redis recovering using an in-memory recording double (or live Redis if up)
        if _redis_available():
            healthy_coord = RedisCoordinator(
                surreal_settings.model_copy(
                    update={"redis_enabled": True, "awareness_presence_ttl_seconds": 5}
                )
            )
            recovered = AwarenessService(surreal_settings, svc.surreal_db, healthy_coord)
            try:
                catchup = recovered.relay_pending_events(ide, p.id)
                assert catchup["relayed"] == 2 and catchup["failed"] == 0
                snap = recovered.get_snapshot(ide, p.id)
                assert snap["unrelayed_events"] == 0
                # Presence expires after short TTL WITHOUT mutating task status to failed!
                recovered.heartbeat_agent(
                    ide, project_id=p.id, agent_id="ide-worker", ttl_seconds=1
                )
                time.sleep(1.3)
                listed = recovered.list_agents(ide, p.id)
                assert listed[0]["presence_status"] == "stale"
                assert listed[0]["progress"]["status"] == AgentStatus.WORKING.value
                assert listed[0]["progress"]["task_id"] == "durable-task-1"
                # Lease acquisition works atomically via SET NX EX
                l1 = healthy_coord.acquire_lease(
                    p.id, "durable-task-1", "ide-worker", ttl_seconds=5
                )
                l2 = healthy_coord.acquire_lease(
                    p.id, "durable-task-1", "other-agent", ttl_seconds=5
                )
                assert l1["acquired"] is True
                assert l2["acquired"] is False
                assert l2["holder_agent_id"] == "ide-worker"
            finally:
                healthy_coord.close()
        else:
            pytest.skip("Local Redis 127.0.0.1:6379 not running for live recovery assertion.")
    finally:
        svc.close()


def test_awareness_rest_endpoints_auth_and_isolation(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    svc = build_container(surreal_settings.model_copy(update={"redis_enabled": _redis_available()}))
    try:
        p1 = svc.projects.register(admin_caller, ProjectCreate(slug="aw-api1", name="AW API 1"))
        p2 = svc.projects.register(admin_caller, ProjectCreate(slug="aw-api2", name="AW API 2"))
        _, k1 = svc.auth.issue_credential(
            admin_caller, client_id="aw-c1", label="AW C1", is_admin=False
        )
        _, k2 = svc.auth.issue_credential(
            admin_caller, client_id="aw-c2", label="AW C2", is_admin=False
        )
        svc.auth.grant_membership(
            admin_caller, project_id=p1.id, client_id="aw-c1", role=Role.AGENT
        )
        svc.auth.grant_membership(
            admin_caller, project_id=p2.id, client_id="aw-c2", role=Role.AGENT
        )

        app = create_app(
            surreal_settings,
            container=svc,
            mount_mcp=False,
            allowed_hosts=["127.0.0.1", "testserver"],
        )
        with TestClient(app) as client:
            h1: dict[str, Any] = {"Authorization": f"Bearer {k1}"}
            h2: dict[str, Any] = {"Authorization": f"Bearer {k2}"}
            reg = client.post(
                f"/api/v1/projects/{p1.id}/awareness/agents",
                headers=h1,
                json={
                    "project_id": p1.id,
                    "agent_id": "api-agent-1",
                    "display_name": "API Agent 1",
                },
            )
            assert reg.status_code == 201
            snap_ok = client.get(f"/api/v1/projects/{p1.id}/awareness/snapshot", headers=h1)
            assert snap_ok.status_code == 200
            assert len(snap_ok.json()["agents"]) == 1
            snap_denied = client.get(f"/api/v1/projects/{p1.id}/awareness/snapshot", headers=h2)
            assert snap_denied.status_code == 403
            health = client.get(f"/api/v1/projects/{p1.id}/awareness/health", headers=h1)
            assert health.status_code == 200
            assert health.json()["surrealdb"] == "ok"
    finally:
        svc.close()
