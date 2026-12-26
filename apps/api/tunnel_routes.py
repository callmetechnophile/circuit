"""Authenticated REST and SSE streaming routes for Continuous Bidirectional Tunnel V0.1."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ecb.domain.exceptions import NotFoundError
from ecb.security.context import CallerContext
from ecb.tunnel.models import (
    AcknowledgeInput,
    CreateSessionInput,
    SendMessageInput,
    SessionStatus,
)


class CloseSessionBody(BaseModel):
    reason: str = "closed_by_client"


class HeartbeatBody(BaseModel):
    extend_ttl_seconds: int | None = None


def build_tunnel_router(get_caller_fn: Any) -> APIRouter:
    """Create `/api/v1/projects/{project_id}/tunnel/*` REST & SSE routes."""
    router = APIRouter(prefix="/api/v1/projects/{project_id}/tunnel", tags=["tunnel-v0.1"])

    @router.post("/sessions", status_code=201)
    def create_session(
        project_id: str, payload: CreateSessionInput, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        bound = payload.model_copy(update={"project_id": project_id})
        return dict(svc.tunnel.create_session(caller, bound).model_dump(mode="json"))

    @router.get("/sessions")
    def list_sessions(
        project_id: str,
        request: Request,
        status: SessionStatus | None = Query(default=None),
        client_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        items = svc.tunnel.list_sessions(caller, project_id, status=status, client_id=client_id)
        return {"sessions": [s.model_dump(mode="json") for s in items]}

    def _assert_project_match(actual_project_id: str, path_project_id: str, label: str) -> None:
        if actual_project_id != path_project_id:
            raise NotFoundError(f"{label} not found in project '{path_project_id}'.")

    @router.get("/sessions/{session_id}")
    def get_session(project_id: str, session_id: str, request: Request) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        sess = svc.tunnel.get_session(caller, session_id)
        _assert_project_match(sess.project_id, project_id, f"Tunnel session '{session_id}'")
        return dict(sess.model_dump(mode="json"))

    @router.post("/sessions/{session_id}/heartbeat")
    def heartbeat(
        project_id: str, session_id: str, body: HeartbeatBody, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        sess = svc.tunnel.get_session(caller, session_id)
        _assert_project_match(sess.project_id, project_id, f"Tunnel session '{session_id}'")
        return dict(
            svc.tunnel.heartbeat(
                caller, session_id, extend_ttl_seconds=body.extend_ttl_seconds
            ).model_dump(mode="json")
        )

    @router.post("/sessions/{session_id}/resume")
    def resume_session(project_id: str, session_id: str, request: Request) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        sess = svc.tunnel.get_session(caller, session_id)
        _assert_project_match(sess.project_id, project_id, f"Tunnel session '{session_id}'")
        return dict(svc.tunnel.resume_session(caller, session_id))

    @router.post("/sessions/{session_id}/close")
    def close_session(
        project_id: str, session_id: str, body: CloseSessionBody, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        sess = svc.tunnel.get_session(caller, session_id)
        _assert_project_match(sess.project_id, project_id, f"Tunnel session '{session_id}'")
        return dict(
            svc.tunnel.close_session(caller, session_id, reason=body.reason).model_dump(mode="json")
        )

    @router.post("/messages", status_code=201)
    def send_message(
        project_id: str, payload: SendMessageInput, request: Request
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        bound = payload.model_copy(update={"project_id": project_id})
        return dict(svc.tunnel.message_send(caller, bound))

    @router.get("/messages")
    def receive_messages(
        project_id: str,
        request: Request,
        recipient_id: str | None = Query(default=None),
        after_sequence: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            svc.tunnel.message_receive(
                caller,
                project_id=project_id,
                recipient_id=recipient_id,
                after_sequence=after_sequence,
                limit=limit,
            )
        )

    @router.get("/messages/wait")
    async def wait_messages(
        project_id: str,
        request: Request,
        recipient_id: str | None = Query(default=None),
        after_sequence: int = Query(default=0, ge=0),
        timeout_seconds: float = Query(default=15.0, ge=0.0, le=30.0),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(
            await asyncio.to_thread(
                svc.tunnel.message_wait,
                caller,
                project_id=project_id,
                recipient_id=recipient_id,
                after_sequence=after_sequence,
                timeout_seconds=timeout_seconds,
                limit=limit,
            )
        )

    @router.get("/messages/{message_id}")
    def message_status(project_id: str, message_id: str, request: Request) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        st = svc.tunnel.message_status(caller, message_id)
        _assert_project_match(
            str(st["message"]["project_id"]), project_id, f"Tunnel message '{message_id}'"
        )
        return dict(st)

    @router.post("/messages/{message_id}/ack")
    def acknowledge_message(
        project_id: str, message_id: str, request: Request, session_id: str | None = None
    ) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        st = svc.tunnel.message_status(caller, message_id)
        _assert_project_match(
            str(st["message"]["project_id"]), project_id, f"Tunnel message '{message_id}'"
        )
        return dict(
            svc.tunnel.message_acknowledge(
                caller, AcknowledgeInput(message_id=message_id, session_id=session_id)
            )
        )

    @router.get("/metrics")
    def tunnel_metrics(project_id: str, request: Request) -> dict[str, Any]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(svc.tunnel.metrics(caller, project_id))

    @router.post("/cleanup")
    def tunnel_cleanup(project_id: str, request: Request) -> dict[str, int]:
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        return dict(svc.tunnel.cleanup_expired(caller, project_id))

    @router.get("/stream")
    async def tunnel_sse_stream(
        project_id: str,
        request: Request,
        after_sequence: int = Query(default=0, ge=0),
        max_events: int = Query(default=100, ge=1, le=500),
        heartbeat_seconds: float = Query(default=10.0, ge=1.0, le=30.0),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        """SSE push stream with `Last-Event-ID` resume cursor for compatible HTTP clients."""
        caller: CallerContext = get_caller_fn(request)
        svc = request.app.state.container
        cursor = after_sequence
        if last_event_id and last_event_id.strip().isdigit():
            cursor = max(cursor, int(last_event_id.strip()))

        async def _events() -> AsyncIterator[str]:
            nonlocal cursor
            sent = 0
            while sent < max_events:
                if await request.is_disconnected():
                    break
                batch = await asyncio.to_thread(
                    svc.tunnel.message_wait,
                    caller,
                    project_id=project_id,
                    after_sequence=cursor,
                    timeout_seconds=heartbeat_seconds,
                    limit=min(20, max_events - sent),
                )
                msgs = batch["messages"]
                if not msgs:
                    yield f"event: heartbeat\ndata: {json.dumps({'cursor': cursor})}\n\n"
                    continue
                for msg in msgs:
                    seq = int(msg["sequence_number"])
                    cursor = max(cursor, seq)
                    sent += 1
                    yield f"id: {seq}\nevent: message\ndata: {json.dumps(msg)}\n\n"

        return StreamingResponse(
            _events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
