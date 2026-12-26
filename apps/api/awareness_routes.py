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

    return router
