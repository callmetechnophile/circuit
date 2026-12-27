"""Integration tests for persistent `CIRCUIT connect web` / `retrieve <chat-id>` / `delete`."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.awareness.web_chats import WebChatService
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, NotFoundError
from ecb.domain.models import ProjectCreate
from ecb.security.context import CallerContext
from ecb.services.container import build_container

pytestmark = [pytest.mark.surrealdb]


class _FakeGh:
    """Deterministic fake GitHubCliAdapter (no network or gh subprocess needed)."""

    def __init__(self) -> None:
        self.head_sha: str | None = "20b1d31511dbf0d3a55ca7f05f6f5e1198a2f812"
        self.head_status: str = "verified"
        self.head_error: str | None = None

    def repo_status(
        self, repo: str, *, branch: str | None = None, run_limit: int = 5
    ) -> dict[str, Any]:
        return {
            "available": True,
            "repo": repo,
            "default_branch": "main",
            "branch": branch or "main",
            "head_sha": self.head_sha,
            "head_status": self.head_status,
            "head_error": self.head_error,
            "fetched_at": "2026-12-26T20:55:00Z",
            "open_pr_count": 0,
            "recent_runs": [],
        }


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


def test_connect_web_reuses_chat_id_retrieves_earlier_chat_and_survives_redis_wipe(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    redis_ok = _redis_up()
    cfg = surreal_settings.model_copy(
        update={
            "redis_enabled": redis_ok,
            "github_freshness_max_age_seconds": 86400 * 3650,
            "github_repo": "callmetechnophile/circuit",
        }
    )
    svc = build_container(cfg)
    fake_gh = _FakeGh()
    svc.web_chats = WebChatService(
        cfg, svc.surreal_db, svc.shared_context, gh_cli=fake_gh  # type: ignore[arg-type]
    )
    try:
        p = svc.projects.register(
            admin_caller,
            ProjectCreate(
                slug="wc-main",
                name="Web Chats Main",
                repo_url="https://github.com/callmetechnophile/circuit",
            ),
        )
        p_other = svc.projects.register(
            admin_caller, ProjectCreate(slug="wc-other", name="Other Project")
        )
        chatgpt = _agent("chatgpt-web", p.id)
        claude = _agent("claude-web", p.id)
        reader = _agent("viewer-ro", p.id, role=Role.READER)
        outsider = _agent("intruder", p_other.id)

        # 1. Initial connect_web mints persistent chat_<20 hex>
        c1 = svc.web_chats.connect_web(
            chatgpt,
            project_id=p.id,
            repo="callmetechnophile/circuit",
            branch="feature/shared-context-window-v0.1",
            title="Initial multi-web chat",
            provider="openai",
        )
        cid1 = c1["chat_id"]
        assert re.match(r"^chat_[0-9a-f]{20}$", cid1)
        assert c1["reused_existing_chat"] is False
        assert c1["retrieve_command"] == f"CIRCUIT retrieve {cid1}"
        assert c1["databases"]["surrealdb"]["connected"] is True
        assert c1["github_freshness"]["head_sha"] == fake_gh.head_sha
        assert c1["github_freshness"]["head_status"] == "verified"

        # 2. Repeated connect_web reuses exact same chat_id until deleted
        c1_again = svc.web_chats.connect_web(
            claude,
            project_id=p.id,
            repo="callmetechnophile/circuit",
            provider="anthropic",
        )
        assert c1_again["chat_id"] == cid1
        assert c1_again["reused_existing_chat"] is True
        agent_ids = {a["agent_id"] for a in c1_again["connected_agents"]}
        assert {"chatgpt-web", "claude-web"}.issubset(agent_ids)

        # Append a redacted turn scoped specifically to cid1 (with pinned_updates synced to chat)
        svc.shared_context.append_turn(
            chatgpt,
            project_id=p.id,
            agent_id="chatgpt-web",
            provider="openai",
            role="assistant",
            content="Earlier chat decision note (secret sk-proj-SECRETVALUE123456).",
            chat_id=cid1,
            idempotency_key="wc-t1",
        )
        svc.web_chats.merge_pinned(
            chatgpt,
            chat_id=cid1,
            pinned_updates={"workflow_stage": "STAGE_2_DESIGN"},
        )

        # 3. new_chat=True mints a second chat_id while cid1 remains retrievable
        c2 = svc.web_chats.connect_web(
            chatgpt,
            project_id=p.id,
            repo="callmetechnophile/circuit",
            title="Second chat",
            provider="openai",
            new_chat=True,
        )
        cid2 = c2["chat_id"]
        assert cid2 != cid1
        assert c2["reused_existing_chat"] is False

        # 4. Retrieve cid1 full window + verify secret redaction & Redis wipe rebuild
        if redis_ok:
            client = svc.web_chats._redis._get_client()
            assert client is not None
            client.delete(
                svc.web_chats._state_key(cid1), svc.web_chats._turns_key(cid1)
            )

        rec = svc.web_chats.retrieve_chat(claude, chat_id=cid1, provider="anthropic")
        assert rec["chat_id"] == cid1
        assert rec["title"] == "Initial multi-web chat"
        if redis_ok:
            assert rec["databases"]["context_source"] == "surrealdb_rebuilt"
        else:
            assert rec["databases"]["context_source"] == "surrealdb_fallback"
        joined = " ".join(t["content"] for t in rec["turns"])
        assert "Earlier chat decision note" in joined
        assert "sk-proj-" not in joined
        assert "[REDACTED]" in joined
        assert rec["token_metrics"]["savings_basis"] == "full_window"
        assert rec["pinned"]["workflow_stage"] == "STAGE_2_DESIGN"
        assert "AUTONOMOUS HANDOFF" in rec["autonomous_directive"]

        # 5. Delta read returns pinned=None AND top-level github_freshness
        delta = svc.web_chats.retrieve_chat(
            reader, chat_id=cid1, since_seq=rec["cursor"], provider="gemini"
        )
        assert delta["mode"] == "delta"
        assert delta["pinned"] is None
        assert delta["empty_delta"] is True
        assert delta["github_freshness"]["head_sha"] == fake_gh.head_sha
        assert delta["token_metrics"]["savings_basis"] == "delta_assumes_caller_holds_prior_state"
        # Reader must NOT have mutated connected_agents
        assert "viewer-ro" not in {a["agent_id"] for a in delta["connected_agents"]}

        # 6. Cross-project caller denied; reader denied delete/connect
        with pytest.raises(AuthorizationError):
            svc.web_chats.retrieve_chat(outsider, chat_id=cid1)
        with pytest.raises(AuthorizationError):
            svc.web_chats.connect_web(reader, project_id=p.id)
        with pytest.raises(AuthorizationError):
            svc.web_chats.delete_chat(reader, chat_id=cid1)

        # 7. Branch lookup failure MUST overwrite stale SHA -> head_unknown
        fake_gh.head_sha = None
        fake_gh.head_status = "unknown"
        fake_gh.head_error = "branch deleted"
        refreshed = svc.web_chats.retrieve_chat(
            claude, chat_id=cid1, since_seq=rec["cursor"], refresh_github=True
        )
        assert refreshed["github_freshness"]["status"] == "head_unknown"
        assert refreshed["github_freshness"]["head_sha"] is None

        # 8. delete_chat soft-deletes & blocks subsequent retrieve_chat
        deleted = svc.web_chats.delete_chat(chatgpt, chat_id=cid1)
        assert deleted["status"] == "DELETED"
        with pytest.raises(NotFoundError):
            svc.web_chats.retrieve_chat(claude, chat_id=cid1)

        # After deleting cid1, cid2 is still active and retrievable
        rec2 = svc.web_chats.retrieve_chat(claude, chat_id=cid2)
        assert rec2["chat_id"] == cid2
    finally:
        svc.close()


def test_web_chat_rest_routes_prevent_cross_project_delete(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    cfg = surreal_settings.model_copy(
        update={
            "redis_enabled": False,
            "auth_enabled": False,
            "github_freshness_max_age_seconds": 86400 * 3650,
            "github_repo": "callmetechnophile/circuit",
        }
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        svc = app.state.container
        svc.web_chats = WebChatService(
            cfg, svc.surreal_db, svc.shared_context, gh_cli=_FakeGh()  # type: ignore[arg-type]
        )
        p1 = svc.projects.register(admin_caller, ProjectCreate(slug="wc-rest-1", name="R1"))
        p2 = svc.projects.register(admin_caller, ProjectCreate(slug="wc-rest-2", name="R2"))

        res = client.post(
            f"/api/v1/projects/{p1.id}/awareness/chats/connect-web",
            json={"title": "REST chat", "provider": "openai"},
        )
        assert res.status_code == 200, res.text
        cid = res.json()["chat_id"]

        # Cross-project DELETE MUST return 404 AND must NOT delete p1's chat!
        bad_del = client.delete(f"/api/v1/projects/{p2.id}/awareness/chats/{cid}")
        assert bad_del.status_code == 404

        still_there = client.get(f"/api/v1/projects/{p1.id}/awareness/chats/{cid}")
        assert still_there.status_code == 200
        assert still_there.json()["status"] == "ACTIVE"

        good_del = client.delete(f"/api/v1/projects/{p1.id}/awareness/chats/{cid}")
        assert good_del.status_code == 200
        assert good_del.json()["status"] == "DELETED"
