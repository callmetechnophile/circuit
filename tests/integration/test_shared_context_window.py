"""Integration tests for the Redis Shared Context Window (5-party relay + token savings)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError
from ecb.domain.models import ProjectCreate
from ecb.security.context import CallerContext
from ecb.services.container import build_container

pytestmark = [pytest.mark.surrealdb]


def _agent(client_id: str, project_id: str) -> CallerContext:
    return CallerContext(
        client_id=client_id,
        origin="stdio" if client_id == "antigravity-local" else "http",
        roles=frozenset({Role.AGENT}),
        allowed_project_ids=frozenset({project_id}),
        is_admin=False,
    )


def _redis_up() -> bool:
    coord = RedisCoordinator(Settings(redis_socket_timeout_seconds=0.5))
    try:
        return bool(coord.health().get("available"))
    finally:
        coord.close()


def test_five_party_relay_delta_token_savings_and_redis_wipe_rebuild(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    redis_ok = _redis_up()
    cfg = surreal_settings.model_copy(
        update={
            "redis_enabled": redis_ok,
            "awareness_context_keep_last_n": 3,
            "awareness_context_max_tokens": 1200,
        }
    )
    svc = build_container(cfg)
    try:
        p = svc.projects.register(admin_caller, ProjectCreate(slug="scw-5p", name="SCW 5-Party"))
        p_other = svc.projects.register(admin_caller, ProjectCreate(slug="scw-iso", name="Other"))
        chatgpt = _agent("chatgpt-web", p.id)
        claude = _agent("claude-web", p.id)
        gemini = _agent("gemini-web", p.id)
        ide = _agent("antigravity-local", p.id)
        outsider = _agent("intruder", p_other.id)
        reader = CallerContext(
            client_id="viewer",
            origin="http",
            roles=frozenset({Role.READER}),
            allowed_project_ids=frozenset({p.id}),
        )

        # Turn 1: ChatGPT Web seeds goal + pinned facts (includes a fake secret to verify redaction)
        t1 = svc.shared_context.append_turn(
            chatgpt,
            project_id=p.id,
            agent_id="planner-chatgpt",
            provider="openai",
            role="assistant",
            content=(
                "Define shared context window architecture for CIRCUIT using Redis hot buffer "
                "plus SurrealDB durable archive. Do not expose sk-proj-TOPSECRET1234567890. "
                + ("Details about delta-cursor token efficiency and pinned state. " * 12)
            ),
            pinned_updates={
                "goal": "Zero-waste cross-agent context handoff",
                "branch": "feature/shared-context-window-v0.1",
            },
            idempotency_key="t1-chatgpt",
        )
        assert t1["duplicate"] is False
        assert "sk-proj-" not in t1["turn"]["content"]
        assert "[REDACTED]" in t1["turn"]["content"]
        assert t1["cursor"] == 1

        # Duplicate retry must NOT allocate a new turn_seq
        t1_dup = svc.shared_context.append_turn(
            chatgpt,
            project_id=p.id,
            agent_id="planner-chatgpt",
            provider="openai",
            role="assistant",
            content="ignored duplicate body",
            idempotency_key="t1-chatgpt",
        )
        assert t1_dup["duplicate"] is True
        assert t1_dup["turn"]["turn_seq"] == 1

        # Turn 2: Claude Web takes over -> gets full window & appends critique
        w_claude = svc.shared_context.get_window(claude, p.id, since_seq=0)
        assert w_claude["cursor"] == 1
        assert w_claude["pinned"]["goal"] == "Zero-waste cross-agent context handoff"
        assert w_claude["turns"][0]["agent_id"] == "planner-chatgpt"
        t2 = svc.shared_context.append_turn(
            claude,
            project_id=p.id,
            agent_id="reviewer-claude",
            provider="anthropic",
            role="assistant",
            content="Agree with Redis hot ring; add automatic SurrealDB rebuild on flush. " * 8,
            idempotency_key="t2-claude",
        )
        assert t2["cursor"] == 2

        # Turn 3: Gemini Web reads DELTA ONLY since seq=1 (omits unchanged pinned/summary!)
        w_gemini = svc.shared_context.get_window(gemini, p.id, since_seq=1)
        assert w_gemini["mode"] == "delta"
        assert w_gemini["pinned"] is None
        assert w_gemini["summary"] is None
        assert [t["turn_seq"] for t in w_gemini["turns"]] == [2]
        assert w_gemini["token_metrics"]["savings_pct"] > 30.0
        t3 = svc.shared_context.append_turn(
            gemini,
            project_id=p.id,
            agent_id="critic-gemini",
            provider="google",
            role="assistant",
            content="Ensure secret redaction runs before writing to Redis or SurrealDB. " * 8,
            idempotency_key="t3-gemini",
        )
        assert t3["cursor"] == 3

        # Turn 4: Antigravity IDE adds real-style GitHub CI state into pinned block
        w_ide = svc.shared_context.get_window(ide, p.id, since_seq=2)
        assert [t["turn_seq"] for t in w_ide["turns"]] == [3]
        t4 = svc.shared_context.append_turn(
            ide,
            project_id=p.id,
            agent_id="builder-ide",
            provider="antigravity",
            role="assistant",
            content="Implemented & verified Redis rebuild.",
            pinned_updates={
                "github_state": {
                    "repo": "callmetechnophile/circuit",
                    "ci": "success",
                    "source": "antigravity-local gh CLI",
                }
            },
            idempotency_key="t4-ide",
        )
        assert t4["cursor"] == 4

        # ChatGPT Web returns -> delta from seq=3 sees ONLY Turn 4 + updated pinned github_state!
        w_back = svc.shared_context.get_window(
            chatgpt, p.id, since_seq=3, known_pinned_version=1
        )
        assert w_back["mode"] == "delta"
        assert [t["turn_seq"] for t in w_back["turns"]] == [4]
        assert w_back["pinned"]["github_state"]["ci"] == "success"
        assert w_back["token_metrics"]["savings_pct"] > 50.0

        # Compact folds older turns into summary and trims Redis ring (DB archive stays intact)
        comp = svc.shared_context.compact(
            ide,
            project_id=p.id,
            new_summary="Goal: Redis+SurrealDB shared context. T1-T3 agreed on delta+redaction.",
            keep_last_n=2,
        )
        assert comp["compacted_up_to_seq"] == 2
        # Requesting seq=0..1 still succeeds via durable SurrealDB fallback
        older = svc.shared_context.get_window(chatgpt, p.id, since_seq=1)
        assert older["source"] == "surrealdb_fallback"
        assert [t["turn_seq"] for t in older["turns"]] == [2, 3, 4]

        # REAL Redis wipe -> transparent automatic rebuild from SurrealDB!
        if redis_ok:
            rclient = svc.shared_context._redis._get_client()
            assert rclient is not None
            rclient.delete(
                svc.shared_context._pinned_key(p.id),
                svc.shared_context._summary_key(p.id),
                svc.shared_context._turns_key(p.id),
            )
            rebuilt = svc.shared_context.get_window(claude, p.id, since_seq=0)
            assert rebuilt["source"] == "surrealdb_rebuilt"
            assert rebuilt["cursor"] == 4
            assert rebuilt["pinned"]["github_state"]["ci"] == "success"
            assert "T1-T3 agreed" in rebuilt["summary"]
            # Subsequent read hits rebuilt Redis hot cache directly!
            hot_again = svc.shared_context.get_window(gemini, p.id, since_seq=3)
            assert hot_again["source"] == "redis_hot"
            assert [t["turn_seq"] for t in hot_again["turns"]] == [4]

        # Project isolation & READER denial
        with pytest.raises(AuthorizationError):
            svc.shared_context.get_window(outsider, p.id)
        with pytest.raises(AuthorizationError):
            svc.shared_context.append_turn(
                reader, project_id=p.id, agent_id="viewer", role="user", content="nope"
            )
    finally:
        svc.close()


def test_shared_context_rest_endpoints_and_isolation(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    svc = build_container(surreal_settings.model_copy(update={"redis_enabled": _redis_up()}))
    try:
        p1 = svc.projects.register(admin_caller, ProjectCreate(slug="scw-api1", name="SCW API 1"))
        p2 = svc.projects.register(admin_caller, ProjectCreate(slug="scw-api2", name="SCW API 2"))
        _, k1 = svc.auth.issue_credential(admin_caller, client_id="scw-c1", label="C1")
        _, k2 = svc.auth.issue_credential(admin_caller, client_id="scw-c2", label="C2")
        svc.auth.grant_membership(
            admin_caller, project_id=p1.id, client_id="scw-c1", role=Role.AGENT
        )
        svc.auth.grant_membership(
            admin_caller, project_id=p2.id, client_id="scw-c2", role=Role.AGENT
        )

        app = create_app(
            surreal_settings,
            container=svc,
            mount_mcp=False,
            allowed_hosts=["127.0.0.1", "testserver"],
        )
        with TestClient(app) as client:
            h1 = {"Authorization": f"Bearer {k1}"}
            h2 = {"Authorization": f"Bearer {k2}"}
            r_add = client.post(
                f"/api/v1/projects/{p1.id}/awareness/context-window/turns",
                headers=h1,
                json={"agent_id": "a1", "provider": "openai", "content": "Hello shared window"},
            )
            assert r_add.status_code == 201
            r_get = client.get(
                f"/api/v1/projects/{p1.id}/awareness/context-window?since_seq=0", headers=h1
            )
            assert r_get.status_code == 200
            assert r_get.json()["turns"][0]["content"] == "Hello shared window"
            r_denied = client.get(
                f"/api/v1/projects/{p1.id}/awareness/context-window", headers=h2
            )
            assert r_denied.status_code == 403
    finally:
        svc.close()


def test_github_freshness_on_delta_reads_head_unknown_and_empty_delta(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    cfg = surreal_settings.model_copy(
        update={"redis_enabled": _redis_up(), "github_freshness_max_age_seconds": 60}
    )
    svc = build_container(cfg)
    try:
        p = svc.projects.register(admin_caller, ProjectCreate(slug="scw-fr", name="Freshness"))
        a = _agent("chatgpt-web", p.id)

        # Missing snapshot reported on read
        w0 = svc.shared_context.get_window(a, p.id, since_seq=0)
        assert w0["github_freshness"]["status"] == "missing"

        # Stale fetched_at MUST be surfaced even on DELTA reads where pinned is None!
        svc.shared_context.append_turn(
            a,
            project_id=p.id,
            agent_id="github-cli",
            provider="github",
            role="system",
            content="old sync",
            pinned_updates={
                "github_state": {
                    "branch": "main",
                    "head_sha": "1111111",
                    "head_status": "verified",
                    "fetched_at": "2020-01-01T00:00:00Z",
                }
            },
        )
        d_stale = svc.shared_context.get_window(a, p.id, since_seq=1)
        assert d_stale["pinned"] is None
        assert d_stale["github_freshness"]["status"] == "stale"
        assert d_stale["github_freshness"]["warning"] is not None
        assert d_stale["empty_delta"] is True
        assert d_stale["cursor_ahead"] is False
        assert d_stale["token_metrics"]["savings_basis"] == (
            "delta_assumes_caller_holds_prior_state"
        )

        # Future cursor sets cursor_ahead=True
        d_ahead = svc.shared_context.get_window(a, p.id, since_seq=99)
        assert d_ahead["empty_delta"] is True
        assert d_ahead["cursor_ahead"] is True

        # Failed/deleted branch lookup clears head_sha -> status=head_unknown on delta reads
        svc.shared_context.append_turn(
            a,
            project_id=p.id,
            agent_id="github-cli",
            provider="github",
            role="system",
            content="branch gone",
            pinned_updates={
                "head_sha": None,
                "github_state": {
                    "branch": "deleted-br",
                    "head_sha": None,
                    "head_status": "unknown",
                    "head_error": "Branch not found (404)",
                    "fetched_at": "2026-12-26T20:00:00Z",
                },
            },
        )
        d_unk = svc.shared_context.get_window(a, p.id, since_seq=2)
        assert d_unk["pinned"] is None
        assert d_unk["github_freshness"]["status"] == "head_unknown"
        assert d_unk["github_freshness"]["head_sha"] is None
        assert "404" in d_unk["github_freshness"]["warning"]
    finally:
        svc.close()
