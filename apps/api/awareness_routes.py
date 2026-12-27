"""Authenticated FastAPI routes for Multi-Agent Awareness Layer V0.1."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from ecb.awareness.models import (
    AgentRegisterInput,
    FindingPublishInput,
    ProgressPublishInput,
)
from ecb.security.context import CallerContext


class HeartbeatAgentBody(BaseModel):
    session_id: str | None = None
    ttl_seconds: int | None = None


class AppendContextTurnBody(BaseModel):
    agent_id: str
    role: str = "assistant"
    content: str
    provider: str = "unknown"
    pinned_updates: dict[str, Any] | None = None
    summary_update: str | None = None
    idempotency_key: str | None = None
    chat_id: str | None = None


class ConnectWebBody(BaseModel):
    branch: str | None = None
    title: str = "Shared web session"
    agent_id: str | None = None
    provider: str = "web"
    chat_id: str | None = None
    new_chat: bool = False


class CompactContextBody(BaseModel):
    new_summary: str
    keep_last_n: int | None = None


def build_awareness_router(get_caller_fn: Any) -> APIRouter:
    """Create `/api/v1/projects/{project_id}/awareness/*` routes (internal, not on OAuth GW)."""
    router = APIRouter(
        prefix="/api/v1/projects/{project_id}/awareness",
        tags=["multi-agent-awareness-v0.1"],
    )

    @router.post("/agents", status_code=201)
    def register_agent(
        project_id: str, payload: AgentRegisterInput, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        bound = payload.model_copy(update={"project_id": project_id})
        return dict(svc.awareness.register_agent(caller, bound))

    @router.get("/agents")
    def list_agents(project_id: str, request: Request) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return {"agents": svc.awareness.list_agents(caller, project_id)}

    @router.post("/agents/{agent_id}/heartbeat")
    def heartbeat_agent(
        project_id: str, agent_id: str, body: HeartbeatAgentBody, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.awareness.heartbeat_agent(
                caller,
                project_id=project_id,
                agent_id=agent_id,
                session_id=body.session_id,
                ttl_seconds=body.ttl_seconds,
            )
        )

    @router.post("/progress", status_code=201)
    def publish_progress(
        project_id: str, payload: ProgressPublishInput, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        bound = payload.model_copy(update={"project_id": project_id})
        return dict(svc.awareness.publish_progress(caller, bound))

    @router.post("/findings", status_code=201)
    def publish_finding(
        project_id: str, payload: FindingPublishInput, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        bound = payload.model_copy(update={"project_id": project_id})
        return dict(svc.awareness.publish_finding(caller, bound))

    @router.get("/snapshot")
    def get_snapshot(
        project_id: str,
        request: Request,
        findings_limit: int = Query(default=20, ge=1, le=200),
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.awareness.get_snapshot(caller, project_id, findings_limit=findings_limit)
        )

    @router.get("/events")
    def replay_events(
        project_id: str,
        request: Request,
        after_cursor: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.awareness.replay_events(
                caller, project_id, after_cursor=after_cursor, limit=limit
            )
        )

    @router.post("/relay")
    def relay_pending(
        project_id: str,
        request: Request,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(svc.awareness.relay_pending_events(caller, project_id, limit=limit))

    @router.get("/health")
    def awareness_health(project_id: str, request: Request) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(svc.awareness.health(caller, project_id))

    @router.post("/context-window/turns", status_code=201)
    def append_context_turn(
        project_id: str, body: AppendContextTurnBody, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.shared_context.append_turn(
                caller,
                project_id=project_id,
                agent_id=body.agent_id,
                role=body.role,
                content=body.content,
                provider=body.provider,
                pinned_updates=body.pinned_updates,
                summary_update=body.summary_update,
                idempotency_key=body.idempotency_key,
                chat_id=body.chat_id,
            )
        )

    @router.get("/context-window")
    def get_context_window(
        project_id: str,
        request: Request,
        since_seq: int = Query(default=0, ge=0),
        max_tokens: int | None = Query(default=None, ge=128, le=32000),
        include_pinned: bool | None = None,
        include_summary: bool | None = None,
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.shared_context.get_window(
                caller,
                project_id,
                since_seq=since_seq,
                max_tokens=max_tokens,
                include_pinned=include_pinned,
                include_summary=include_summary,
            )
        )

    @router.post("/context-window/compact")
    def compact_context_window(
        project_id: str, body: CompactContextBody, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.shared_context.compact(
                caller,
                project_id=project_id,
                new_summary=body.new_summary,
                keep_last_n=body.keep_last_n,
            )
        )

    @router.post("/chats/connect-web")
    def connect_web_route(
        project_id: str, body: ConnectWebBody, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        proj = svc.projects.get(caller, project_id)
        repo = proj.repo_url or svc.settings.github_repo
        return dict(
            svc.web_chats.connect_web(
                caller,
                project_id=project_id,
                repo=str(repo) if repo else None,
                branch=body.branch,
                title=body.title,
                agent_id=body.agent_id,
                provider=body.provider,
                chat_id=body.chat_id,
                new_chat=body.new_chat,
            )
        )

    @router.get("/chats")
    def list_web_chats_route(
        project_id: str,
        request: Request,
        include_deleted: bool = False,
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return {
            "chats": svc.web_chats.list_chats(
                caller, project_id, include_deleted=include_deleted
            )
        }

    @router.get("/chats/{chat_id}")
    def retrieve_web_chat_route(
        project_id: str,
        chat_id: str,
        request: Request,
        since_seq: int = Query(default=0, ge=0),
        max_tokens: int | None = Query(default=None, ge=128, le=32000),
        refresh_github: bool = False,
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.web_chats.retrieve_chat(
                caller,
                chat_id=chat_id,
                since_seq=since_seq,
                max_tokens=max_tokens,
                refresh_github=refresh_github,
                expected_project_id=project_id,
            )
        )

    @router.delete("/chats/{chat_id}")
    def delete_web_chat_route(
        project_id: str, chat_id: str, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.web_chats.delete_chat(
                caller, chat_id=chat_id, expected_project_id=project_id
            )
        )

    return router
