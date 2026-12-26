"""Persistent session manager, durable event queue, and delivery manager for Tunnel V0.1."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import random
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from adapters.surrealdb.client import SurrealDatabase
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, ConflictError, DomainError, NotFoundError
from ecb.domain.models import new_uuid, utc_now
from ecb.logging import log_event
from ecb.security.context import CallerContext
from ecb.tunnel.models import (
    AcknowledgeInput,
    CreateSessionInput,
    DeliveryStatus,
    MessageType,
    SendMessageInput,
    SessionStatus,
    TunnelAckDTO,
    TunnelDeliveryAttemptDTO,
    TunnelMessageDTO,
    TunnelSessionDTO,
    payload_byte_size,
)

_logger = logging.getLogger("ecb.tunnel")

_SESSIONS = "tunnel_sessions"
_COUNTERS = "tunnel_counters"
_MESSAGES = "tunnel_messages"
_ACKS = "tunnel_acknowledgements"
_ATTEMPTS = "tunnel_delivery_attempts"
_PENDING_STATES = (
    DeliveryStatus.QUEUED.value,
    DeliveryStatus.DELIVERED.value,
    DeliveryStatus.RETRYING.value,
)
_MAX_TX_RETRIES = 6


_PAIR_CODE_TTL_SECONDS = 300  # Pairing hash valid strictly for 5 minutes


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out.pop("id", None)
    return out


class TunnelService:
    """Shared CIRCUIT Continuous Bidirectional Tunnel V0.1 application service.

    Guarantees:
    - Project-scoped authorization & client ownership checks on every operation.
    - At-least-once durable delivery in SurrealDB (`127.0.0.1:8010` loopback only).
    - Atomic per-project monotonic sequence allocation with conflict retry.
    - Producer idempotency via unique `(project_id, sender_id, idempotency_key)`.
    - Consumer idempotent acknowledgements via deterministic `ack_id`.
    - Zero message-payload or credential logging.
    """

    def __init__(self, settings: Settings, surreal_db: SurrealDatabase) -> None:
        self._settings = settings
        self._db = surreal_db
        self._seq_lock = threading.RLock()
        self._cond = threading.Condition()

    # ------------------------------------------------------------------
    # Authorization helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _require_project_access(caller: CallerContext, project_id: str) -> None:
        if not caller.can_access_project(project_id):
            raise AuthorizationError(
                f"Client '{caller.client_id}' is not authorized for project '{project_id}'."
            )

    @staticmethod
    def _require_writer(caller: CallerContext, project_id: str) -> None:
        TunnelService._require_project_access(caller, project_id)
        if caller.is_admin:
            return
        if not caller.roles or caller.roles == frozenset({Role.READER}):
            raise AuthorizationError(
                "Read-only clients cannot create sessions, send, receive, or acknowledge messages."
            )

    @staticmethod
    def _require_session_owner_or_admin(caller: CallerContext, session: TunnelSessionDTO) -> None:
        TunnelService._require_project_access(caller, session.project_id)
        if caller.is_admin:
            return
        if session.client_id != caller.client_id:
            raise AuthorizationError(
                f"Client '{caller.client_id}' cannot operate on session owned by "
                f"'{session.client_id}'."
            )

    def _notify_waiters(self) -> None:
        with self._cond:
            self._cond.notify_all()

    # ------------------------------------------------------------------
    # Session lifecycle helpers
    # ------------------------------------------------------------------

    def _load_session(self, session_id: str) -> TunnelSessionDTO:
        rows = self._db.query_rows(
            f"SELECT * FROM type::thing('{_SESSIONS}', $sid);",
            {"sid": session_id},
        )
        if not rows:
            raise NotFoundError(f"Tunnel session '{session_id}' not found.")
        return TunnelSessionDTO.model_validate(_clean_row(rows[0]))

    def _save_session(self, session: TunnelSessionDTO) -> TunnelSessionDTO:
        data = session.model_dump(mode="json")
        data["created_at"] = _iso(session.created_at)
        data["last_seen"] = _iso(session.last_seen)
        data["expires_at"] = _iso(session.expires_at)
        if session.pair_expires_at is not None:
            data["pair_expires_at"] = _iso(session.pair_expires_at)
        self._db.query_checked(
            "UPSERT type::thing($table, $sid) CONTENT $data;",
            {"table": _SESSIONS, "sid": session.session_id, "data": data},
        )
        return session

    def _refresh_session_liveness(self, session: TunnelSessionDTO) -> TunnelSessionDTO:
        if session.session_status in (SessionStatus.CLOSED, SessionStatus.EXPIRED):
            return session
        now = utc_now()
        if session.expires_at <= now:
            session.session_status = SessionStatus.EXPIRED
            return self._save_session(session)
        hb_deadline = session.last_seen + timedelta(
            seconds=self._settings.tunnel_heartbeat_timeout_seconds
        )
        if session.session_status == SessionStatus.ACTIVE and hb_deadline <= now:
            session.session_status = SessionStatus.DISCONNECTED
            return self._save_session(session)
        return session

    # ------------------------------------------------------------------
    # Session Manager operations
    # ------------------------------------------------------------------

    def create_session(
        self, caller: CallerContext, payload: CreateSessionInput
    ) -> TunnelSessionDTO:
        started = time.perf_counter()
        self._require_writer(caller, payload.project_id)
        now = utc_now()
        ttl = payload.ttl_seconds or self._settings.tunnel_session_ttl_seconds
        session = TunnelSessionDTO(
            session_id=new_uuid(),
            project_id=payload.project_id,
            client_id=caller.client_id,
            client_type=payload.client_type,
            transport=payload.transport,
            session_status=SessionStatus.ACTIVE,
            created_at=now,
            last_seen=now,
            expires_at=now + timedelta(seconds=ttl),
            last_acknowledged_sequence=0,
            metadata=dict(payload.metadata),
        )
        self._save_session(session)
        log_event(
            _logger,
            logging.INFO,
            "tunnel session created",
            request_id=caller.request_id,
            project_id=session.project_id,
            client_id=caller.client_id,
            operation="create_session",
            result=session.session_status.value,
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
        return session

    def get_session(self, caller: CallerContext, session_id: str) -> TunnelSessionDTO:
        session = self._load_session(session_id)
        self._require_project_access(caller, session.project_id)
        return self._refresh_session_liveness(session)

    def heartbeat(
        self, caller: CallerContext, session_id: str, *, extend_ttl_seconds: int | None = None
    ) -> TunnelSessionDTO:
        self._require_writer(caller, self._load_session(session_id).project_id)
        session = self._refresh_session_liveness(self._load_session(session_id))
        self._require_session_owner_or_admin(caller, session)
        if session.session_status == SessionStatus.CLOSED:
            raise ConflictError(f"Cannot heartbeat closed session '{session_id}'.")
        if session.session_status == SessionStatus.EXPIRED:
            raise ConflictError(f"Session '{session_id}' has expired; create a new session.")
        now = utc_now()
        ttl = extend_ttl_seconds or self._settings.tunnel_session_ttl_seconds
        session.last_seen = now
        session.expires_at = now + timedelta(seconds=ttl)
        session.session_status = SessionStatus.ACTIVE
        return self._save_session(session)

    def resume_session(self, caller: CallerContext, session_id: str) -> dict[str, Any]:
        """Reconnect an ACTIVE or DISCONNECTED session and recover pending ordered messages."""
        session = self._refresh_session_liveness(self._load_session(session_id))
        self._require_writer(caller, session.project_id)
        self._require_session_owner_or_admin(caller, session)
        if session.session_status == SessionStatus.CLOSED:
            raise ConflictError(f"Cannot resume closed session '{session_id}'.")
        if session.session_status == SessionStatus.EXPIRED:
            raise ConflictError(f"Session '{session_id}' expired; create a new session.")
        now = utc_now()
        session.last_seen = now
        session.expires_at = now + timedelta(seconds=self._settings.tunnel_session_ttl_seconds)
        session.session_status = SessionStatus.ACTIVE
        self._save_session(session)
        recovery = self.message_resume(
            caller,
            project_id=session.project_id,
            session_id=session.session_id,
            after_sequence=session.last_acknowledged_sequence,
        )
        return {"session": session.model_dump(mode="json"), **recovery}

    def close_session(
        self, caller: CallerContext, session_id: str, *, reason: str = "closed_by_client"
    ) -> TunnelSessionDTO:
        session = self._load_session(session_id)
        self._require_writer(caller, session.project_id)
        self._require_session_owner_or_admin(caller, session)
        session.session_status = SessionStatus.CLOSED
        session.closed_reason = reason[:200]
        session.last_seen = utc_now()
        self._save_session(session)
        log_event(
            _logger,
            logging.INFO,
            "tunnel session closed",
            request_id=caller.request_id,
            project_id=session.project_id,
            client_id=caller.client_id,
            operation="close_session",
            result=session.session_status.value,
        )
        return session

    def list_sessions(
        self,
        caller: CallerContext,
        project_id: str,
        *,
        status: SessionStatus | None = None,
        client_id: str | None = None,
    ) -> list[TunnelSessionDTO]:
        self._require_project_access(caller, project_id)
        clauses = ["project_id = $pid"]
        params: dict[str, Any] = {"pid": project_id}
        if status is not None:
            clauses.append("session_status = $st")
            params["st"] = status.value
        if client_id is not None:
            clauses.append("client_id = $cid")
            params["cid"] = client_id
        rows = self._db.query_rows(
            f"SELECT * FROM {_SESSIONS} WHERE {' AND '.join(clauses)} ORDER BY created_at DESC;",
            params,
        )
        return [
            self._refresh_session_liveness(TunnelSessionDTO.model_validate(_clean_row(r)))
            for r in rows
        ]

    # ------------------------------------------------------------------
    # One-Hash Automatic Conversation Pairing (pair / join)
    # ------------------------------------------------------------------

    @staticmethod
    def _hash_pair_code(pair_code: str) -> str:
        return hashlib.sha256(pair_code.strip().lower().encode("utf-8")).hexdigest()

    def _active_linked_session(self, project_id: str, client_id: str) -> TunnelSessionDTO | None:
        rows = self._db.query_rows(
            f"SELECT * FROM {_SESSIONS} "
            "WHERE project_id = $pid AND client_id = $cid "
            "AND session_status IN ['ACTIVE', 'DISCONNECTED'] AND peer_session_id != NONE "
            "ORDER BY created_at DESC LIMIT 1;",
            {"pid": project_id, "cid": client_id},
        )
        if not rows:
            return None
        sess = self._refresh_session_liveness(TunnelSessionDTO.model_validate(_clean_row(rows[0])))
        if (
            sess.session_status in (SessionStatus.ACTIVE, SessionStatus.DISCONNECTED)
            and sess.peer_session_id
        ):
            return sess
        return None

    def pair_conversation(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        conversation_title: str = "Untitled conversation",
        client_type: str = "web",
        transport: str = "streamable-http",
        ttl_seconds: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a session bound to a 5-min pairing hash (rejects if already linked)."""
        self._require_writer(caller, project_id)
        existing_link = self._active_linked_session(project_id, caller.client_id)
        if existing_link is not None:
            raise ConflictError(
                "Already connected to an active peer session in this project "
                f"(session '{existing_link.session_id}'). Run 'CIRCUIT disconnect' first."
            )
        now = utc_now()
        ttl = ttl_seconds or self._settings.tunnel_session_ttl_seconds
        pair_expires_at = now + timedelta(seconds=_PAIR_CODE_TTL_SECONDS)
        seed = f"{project_id}|{caller.client_id}|{conversation_title}|{_iso(now)}|{new_uuid()}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        pair_code = f"cir_{digest[:20]}"
        pair_hash = self._hash_pair_code(pair_code)
        session = TunnelSessionDTO(
            session_id=new_uuid(),
            project_id=project_id,
            client_id=caller.client_id,
            client_type=client_type,
            transport=transport,
            session_status=SessionStatus.ACTIVE,
            created_at=now,
            last_seen=now,
            expires_at=now + timedelta(seconds=ttl),
            last_acknowledged_sequence=0,
            pair_hash=pair_hash,
            pair_expires_at=pair_expires_at,
            conversation_title=conversation_title[:160],
            metadata=dict(metadata or {}),
        )
        self._save_session(session)
        log_event(
            _logger,
            logging.INFO,
            "tunnel conversation paired",
            request_id=caller.request_id,
            project_id=project_id,
            client_id=caller.client_id,
            operation="pair_conversation",
            result="PAIRED",
        )
        peer_hint = (
            "your web agent (ChatGPT / Claude / Gemini)"
            if client_type.strip().lower() in ("ide", "local", "desktop")
            else "your local IDE (Antigravity / Cursor / Claude Code)"
        )
        return {
            "pair_code": pair_code,
            "paste_prompt": f"CIRCUIT join {pair_code}",
            "session_id": session.session_id,
            "project_id": session.project_id,
            "conversation_title": session.conversation_title,
            "client_id": session.client_id,
            "pair_expires_at": _iso(pair_expires_at),
            "pair_ttl_seconds": _PAIR_CODE_TTL_SECONDS,
            "expires_at": _iso(session.expires_at),
            "next_step": (
                f"Paste 'CIRCUIT join {pair_code}' into {peer_hint} within 5 minutes."
            ),
        }

    def join_conversation(
        self,
        caller: CallerContext,
        *,
        pair_code: str,
        client_type: str = "ide",
        transport: str = "stdio",
    ) -> dict[str, Any]:
        """Verify a 5-min pairing hash in SurrealDB, link peers, and reject duplicate links."""
        cleaned = pair_code.strip().strip('"').strip("'").lower()
        if not cleaned.startswith("cir_") or len(cleaned) < 12:
            raise DomainError("Invalid pairing code format (expected cir_...).", code="VALIDATION")
        pair_hash = self._hash_pair_code(cleaned)
        rows = self._db.query_rows(
            f"SELECT * FROM {_SESSIONS} WHERE pair_hash = $ph ORDER BY created_at ASC LIMIT 1;",
            {"ph": pair_hash},
        )
        if not rows:
            raise NotFoundError("Pairing code not found, already used, or disconnected.")
        peer = self._refresh_session_liveness(TunnelSessionDTO.model_validate(_clean_row(rows[0])))
        self._require_writer(caller, peer.project_id)
        if peer.session_status in (SessionStatus.CLOSED, SessionStatus.EXPIRED):
            raise ConflictError(
                f"Paired session is {peer.session_status.value}; generate a new pairing code."
            )
        now = utc_now()
        if peer.pair_expires_at is not None and peer.pair_expires_at <= now:
            # Scrub expired hash so it can never be queried again.
            peer.pair_hash = None
            peer.pair_expires_at = None
            self._save_session(peer)
            raise ConflictError(
                "Pairing code expired (5-minute limit). Run 'CIRCUIT connect' again."
            )
        if peer.peer_session_id is not None:
            raise ConflictError(
                "Connection already established for this pairing code. "
                "Run 'CIRCUIT disconnect' first before reconnecting."
            )
        existing_link = self._active_linked_session(peer.project_id, caller.client_id)
        if existing_link is not None:
            raise ConflictError(
                "Already connected to an active peer session in this project "
                f"(session '{existing_link.session_id}'). Run 'CIRCUIT disconnect' first."
            )
        ttl = self._settings.tunnel_session_ttl_seconds
        local_sess = TunnelSessionDTO(
            session_id=new_uuid(),
            project_id=peer.project_id,
            client_id=caller.client_id,
            client_type=client_type,
            transport=transport,
            session_status=SessionStatus.ACTIVE,
            created_at=now,
            last_seen=now,
            expires_at=now + timedelta(seconds=ttl),
            last_acknowledged_sequence=0,
            pair_hash=None,
            pair_expires_at=None,
            conversation_title=peer.conversation_title,
            peer_session_id=peer.session_id,
            peer_client_id=peer.client_id,
        )
        self._save_session(local_sess)
        # Cross-link peer session automatically and scrub used pairing hash immediately.
        peer.peer_session_id = local_sess.session_id
        peer.peer_client_id = caller.client_id
        peer.pair_hash = None
        peer.pair_expires_at = None
        peer.last_seen = now
        self._save_session(peer)

        # Notify web peer automatically via the durable queue (zero manual screenshot needed).
        self.message_send(
            caller,
            SendMessageInput(
                project_id=peer.project_id,
                session_id=local_sess.session_id,
                recipient_id=peer.client_id,
                message_type=MessageType.SYSTEM,
                idempotency_key=f"peer-join-{local_sess.session_id}",
                payload={
                    "event": "peer_joined",
                    "peer_client_id": caller.client_id,
                    "peer_session_id": local_sess.session_id,
                    "conversation_title": peer.conversation_title,
                },
            ),
        )
        pending = self.message_receive(caller, project_id=peer.project_id)
        log_event(
            _logger,
            logging.INFO,
            "tunnel conversation joined",
            request_id=caller.request_id,
            project_id=peer.project_id,
            client_id=caller.client_id,
            operation="join_conversation",
            result="CONNECTED",
        )
        return {
            "connected": True,
            "session_id": local_sess.session_id,
            "project_id": peer.project_id,
            "conversation_title": peer.conversation_title,
            "peer_client_id": peer.client_id,
            "peer_session_id": peer.session_id,
            "pending_messages": pending["messages"],
            "pending_count": pending["count"],
        }

    def disconnect_conversation(
        self,
        caller: CallerContext,
        *,
        session_id: str | None = None,
        pair_code: str | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Disconnect both linked sessions and permanently delete their pairing hash key."""
        target: TunnelSessionDTO | None = None
        if session_id:
            target = self._load_session(session_id)
        elif pair_code:
            cleaned = pair_code.strip().strip('"').strip("'").lower()
            ph = self._hash_pair_code(cleaned)
            rows = self._db.query_rows(
                f"SELECT * FROM {_SESSIONS} WHERE pair_hash = $ph "
                "ORDER BY created_at DESC LIMIT 1;",
                {"ph": ph},
            )
            if not rows:
                raise NotFoundError("Pairing code not found or already disconnected.")
            target = TunnelSessionDTO.model_validate(_clean_row(rows[0]))
        else:
            clauses = ["client_id = $cid", "session_status IN ['ACTIVE', 'DISCONNECTED']"]
            params: dict[str, Any] = {"cid": caller.client_id}
            if project_id:
                clauses.append("project_id = $pid")
                params["pid"] = project_id
            rows = self._db.query_rows(
                f"SELECT * FROM {_SESSIONS} WHERE {' AND '.join(clauses)} "
                "ORDER BY created_at DESC LIMIT 1;",
                params,
            )
            if rows:
                target = TunnelSessionDTO.model_validate(_clean_row(rows[0]))
        if target is None:
            raise NotFoundError("No active paired session found to disconnect.")

        self._require_writer(caller, target.project_id)
        if (
            not caller.is_admin
            and target.client_id != caller.client_id
            and target.peer_client_id != caller.client_id
        ):
            raise AuthorizationError("Cannot disconnect a session owned by another client.")

        now = utc_now()
        peer_id = target.peer_session_id
        peer_client = target.peer_client_id
        old_hash = target.pair_hash
        closed_ids: list[str] = []

        # Notify peer best-effort before closing so it sees disconnect cleanly.
        if peer_client and target.session_status == SessionStatus.ACTIVE:
            with contextlib.suppress(Exception):
                self.message_send(
                    caller,
                    SendMessageInput(
                        project_id=target.project_id,
                        session_id=target.session_id,
                        recipient_id=peer_client,
                        message_type=MessageType.SYSTEM,
                        idempotency_key=f"peer-disconnect-{target.session_id}",
                        payload={
                            "event": "peer_disconnected",
                            "by_client_id": caller.client_id,
                            "session_id": target.session_id,
                        },
                    ),
                )

        for sid in [s for s in (target.session_id, peer_id) if s]:
            try:
                s = self._load_session(sid)
                s.session_status = SessionStatus.CLOSED
                s.closed_reason = "disconnected_by_user"
                s.pair_hash = None
                s.pair_expires_at = None
                s.peer_session_id = None
                s.peer_client_id = None
                s.last_seen = now
                self._save_session(s)
                closed_ids.append(sid)
            except NotFoundError:
                pass

        # Ensure no leftover session still carries the deleted pairing hash.
        if old_hash:
            self._db.query_checked(
                f"UPDATE {_SESSIONS} SET pair_hash = NONE, pair_expires_at = NONE, "
                "session_status = 'CLOSED', closed_reason = 'disconnected_by_user' "
                "WHERE pair_hash = $ph;",
                {"ph": old_hash},
            )

        log_event(
            _logger,
            logging.INFO,
            "tunnel conversation disconnected",
            request_id=caller.request_id,
            project_id=target.project_id,
            client_id=caller.client_id,
            operation="disconnect_conversation",
            result="DISCONNECTED",
        )
        return {
            "disconnected": True,
            "hash_deleted": True,
            "hash_cleared_on_disconnect": bool(old_hash),
            "closed_sessions": closed_ids,
            "project_id": target.project_id,
        }

    # ------------------------------------------------------------------
    # Durable Event Queue & Delivery Manager
    # ------------------------------------------------------------------

    def _expire_messages(self, project_id: str) -> int:
        now_iso = _iso(utc_now())
        rows = self._db.query_rows(
            f"SELECT message_id FROM {_MESSAGES} "
            "WHERE project_id = $pid AND expires_at <= $now "
            "AND delivery_status IN ['CREATED', 'QUEUED', 'DELIVERED', 'RETRYING'];",
            {"pid": project_id, "now": now_iso},
        )
        if not rows:
            return 0
        self._db.query_checked(
            f"UPDATE {_MESSAGES} SET delivery_status = 'EXPIRED' "
            "WHERE project_id = $pid AND expires_at <= $now "
            "AND delivery_status IN ['CREATED', 'QUEUED', 'DELIVERED', 'RETRYING'];",
            {"pid": project_id, "now": now_iso},
        )
        return len(rows)

    def _load_message(self, message_id: str) -> TunnelMessageDTO:
        rows = self._db.query_rows(
            f"SELECT * FROM type::thing('{_MESSAGES}', $mid);",
            {"mid": message_id},
        )
        if not rows:
            raise NotFoundError(f"Tunnel message '{message_id}' not found.")
        return TunnelMessageDTO.model_validate(_clean_row(rows[0]))

    def _pending_count(self, project_id: str) -> int:
        rows = self._db.query_rows(
            f"SELECT count() AS total FROM {_MESSAGES} "
            "WHERE project_id = $pid AND delivery_status IN $states GROUP ALL;",
            {"pid": project_id, "states": list(_PENDING_STATES)},
        )
        if not rows:
            return 0
        return int(rows[0].get("total") or 0)

    def _find_by_idempotency(
        self, project_id: str, sender_id: str, idempotency_key: str
    ) -> TunnelMessageDTO | None:
        rows = self._db.query_rows(
            f"SELECT * FROM {_MESSAGES} "
            "WHERE project_id = $pid AND sender_id = $sid AND idempotency_key = $ikey LIMIT 1;",
            {"pid": project_id, "sid": sender_id, "ikey": idempotency_key},
        )
        if not rows:
            return None
        return TunnelMessageDTO.model_validate(_clean_row(rows[0]))

    def message_send(self, caller: CallerContext, payload: SendMessageInput) -> dict[str, Any]:
        started = time.perf_counter()
        self._require_writer(caller, payload.project_id)
        session = self._refresh_session_liveness(self._load_session(payload.session_id))
        if session.project_id != payload.project_id:
            raise AuthorizationError("Session does not belong to target project.")
        self._require_session_owner_or_admin(caller, session)
        if session.session_status in (SessionStatus.CLOSED, SessionStatus.EXPIRED):
            raise ConflictError(
                f"Cannot send on session '{session.session_id}' ({session.session_status.value})."
            )

        pbytes = payload_byte_size(payload.payload)
        if pbytes > self._settings.tunnel_max_payload_bytes:
            raise DomainError(
                f"Message payload ({pbytes} B) exceeds limit "
                f"({self._settings.tunnel_max_payload_bytes} B).",
                code="PAYLOAD_TOO_LARGE",
            )

        ikey = (payload.idempotency_key or new_uuid()).strip()
        existing = self._find_by_idempotency(payload.project_id, caller.client_id, ikey)
        if existing is not None:
            return {"message": existing.model_dump(mode="json"), "duplicate": True}

        self._expire_messages(payload.project_id)
        if self._pending_count(payload.project_id) >= self._settings.tunnel_max_queue_depth:
            raise ConflictError(
                f"Queue depth limit ({self._settings.tunnel_max_queue_depth}) reached "
                f"for project '{payload.project_id}'."
            )

        now = utc_now()
        ttl = payload.ttl_seconds or self._settings.tunnel_message_ttl_seconds
        msg_id = new_uuid()
        base_doc = {
            "message_id": msg_id,
            "session_id": payload.session_id,
            "project_id": payload.project_id,
            "sender_id": caller.client_id,
            "recipient_id": payload.recipient_id.strip(),
            "message_type": payload.message_type.value,
            "payload": dict(payload.payload),
            "created_at": _iso(now),
            "expires_at": _iso(now + timedelta(seconds=ttl)),
            "delivery_status": DeliveryStatus.QUEUED.value,
            "retry_count": 0,
            "max_retries": self._settings.tunnel_max_retries,
            "idempotency_key": ikey,
            "correlation_id": payload.correlation_id,
            "delivered_at": None,
            "acknowledged_at": None,
            "next_retry_at": None,
            "last_error": None,
        }

        last_err: Exception | None = None
        saved: TunnelMessageDTO | None = None
        for attempt in range(_MAX_TX_RETRIES):
            try:
                with self._seq_lock:
                    results = self._db.execute_transaction(
                        [
                            f"LET $ctr = (UPSERT type::thing('{_COUNTERS}', $pid) "
                            "SET seq += 1 RETURN AFTER)",
                            "LET $seq = $ctr[0].seq",
                            "LET $doc = $base_doc",
                            f"CREATE type::thing('{_MESSAGES}', $mid) CONTENT {{"
                            "message_id: $doc.message_id, session_id: $doc.session_id, "
                            "project_id: $doc.project_id, sender_id: $doc.sender_id, "
                            "recipient_id: $doc.recipient_id, sequence_number: $seq, "
                            "message_type: $doc.message_type, payload: $doc.payload, "
                            "created_at: $doc.created_at, expires_at: $doc.expires_at, "
                            "delivery_status: $doc.delivery_status, "
                            "retry_count: $doc.retry_count, max_retries: $doc.max_retries, "
                            "idempotency_key: $doc.idempotency_key, "
                            "correlation_id: $doc.correlation_id, "
                            "delivered_at: NONE, acknowledged_at: NONE, "
                            "next_retry_at: NONE, last_error: NONE"
                            "} RETURN AFTER",
                        ],
                        {"pid": payload.project_id, "mid": msg_id, "base_doc": base_doc},
                    )
                created_payload = results[-1]
                row = created_payload[0] if isinstance(created_payload, list) else created_payload
                saved = TunnelMessageDTO.model_validate(_clean_row(row))
                break
            except (ConflictError, RuntimeError) as exc:
                # Duplicate idempotency key race -> return existing idempotently
                dup = self._find_by_idempotency(payload.project_id, caller.client_id, ikey)
                if dup is not None:
                    return {"message": dup.model_dump(mode="json"), "duplicate": True}
                last_err = exc
                if attempt < _MAX_TX_RETRIES - 1:
                    time.sleep(0.01 * (2**attempt) + random.uniform(0.0, 0.015))
                else:
                    raise
        if saved is None:
            raise RuntimeError(f"Failed to persist tunnel message: {last_err}")

        # Keep sender session alive on activity.
        session.last_seen = now
        self._save_session(session)
        self._notify_waiters()
        log_event(
            _logger,
            logging.INFO,
            "tunnel message queued",
            request_id=caller.request_id,
            project_id=saved.project_id,
            client_id=caller.client_id,
            operation="message_send",
            result=saved.delivery_status.value,
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
        return {"message": saved.model_dump(mode="json"), "duplicate": False}

    def _record_delivery_attempt(
        self, msg: TunnelMessageDTO, recipient_id: str, status: str, error: str | None = None
    ) -> None:
        attempt = TunnelDeliveryAttemptDTO(
            attempt_id=new_uuid(),
            message_id=msg.message_id,
            project_id=msg.project_id,
            session_id=msg.session_id,
            recipient_id=recipient_id,
            attempt_number=msg.retry_count + 1,
            status=status,
            attempted_at=utc_now(),
            error=error,
        )
        data = attempt.model_dump(mode="json")
        data["attempted_at"] = _iso(attempt.attempted_at)
        self._db.query_checked(
            f"CREATE type::thing('{_ATTEMPTS}', $aid) CONTENT $data;",
            {"aid": attempt.attempt_id, "data": data},
        )

    def _deliver_batch(
        self,
        caller: CallerContext,
        project_id: str,
        rows: list[dict[str, Any]],
        seen_ids: set[str],
    ) -> tuple[list[dict[str, Any]], int, int]:
        now = utc_now()
        delivered: list[dict[str, Any]] = []
        suppressed = 0
        highest_seq = 0
        for row in rows:
            msg = TunnelMessageDTO.model_validate(_clean_row(row))
            if msg.sequence_number > highest_seq:
                highest_seq = msg.sequence_number
            if msg.message_id in seen_ids:
                suppressed += 1
                continue
            if msg.delivery_status in (DeliveryStatus.QUEUED, DeliveryStatus.RETRYING):
                msg.delivery_status = DeliveryStatus.DELIVERED
                msg.delivered_at = now
                self._db.query_checked(
                    f"UPDATE type::thing('{_MESSAGES}', $mid) SET "
                    "delivery_status = 'DELIVERED', delivered_at = $dt;",
                    {"mid": msg.message_id, "dt": _iso(now)},
                )
            self._record_delivery_attempt(msg, caller.client_id, "DELIVERED")
            delivered.append(msg.model_dump(mode="json"))
        return delivered, highest_seq, suppressed

    def message_receive(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        recipient_id: str | None = None,
        after_sequence: int = 0,
        limit: int = 50,
        include_delivered: bool = False,
        seen_message_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        self._require_writer(caller, project_id)
        target = (recipient_id or caller.client_id).strip()
        if target != caller.client_id and not caller.is_admin:
            raise AuthorizationError("Cannot receive messages addressed to another client.")
        self._expire_messages(project_id)
        states = (
            ["QUEUED", "RETRYING", "DELIVERED"] if include_delivered else ["QUEUED", "RETRYING"]
        )
        safe_limit = max(1, min(limit, 200))
        rows = self._db.query_rows(
            f"SELECT * FROM {_MESSAGES} "
            "WHERE project_id = $pid AND recipient_id = $rid "
            "AND sequence_number > $after AND delivery_status IN $states "
            "ORDER BY sequence_number ASC LIMIT $lim;",
            {
                "pid": project_id,
                "rid": target,
                "after": max(0, after_sequence),
                "states": states,
                "lim": safe_limit,
            },
        )
        seen = set(seen_message_ids or [])
        delivered, highest_seq, suppressed = self._deliver_batch(caller, project_id, rows, seen)
        return {
            "messages": delivered,
            "cursor": max(after_sequence, highest_seq),
            "suppressed_duplicates": suppressed,
            "count": len(delivered),
        }

    def message_wait(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        recipient_id: str | None = None,
        after_sequence: int = 0,
        timeout_seconds: float = 15.0,
        limit: int = 20,
        seen_message_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Bounded long-poll interoperable across ChatGPT Web, Claude, Gemini, and STDIO."""
        self._require_writer(caller, project_id)
        clamped = max(0.0, min(timeout_seconds, float(self._settings.tunnel_max_wait_seconds)))
        deadline = time.monotonic() + clamped
        while True:
            batch = self.message_receive(
                caller,
                project_id=project_id,
                recipient_id=recipient_id,
                after_sequence=after_sequence,
                limit=limit,
                seen_message_ids=seen_message_ids,
            )
            if batch["count"] > 0 or time.monotonic() >= deadline:
                batch["timed_out"] = batch["count"] == 0
                return batch
            remaining = max(0.0, deadline - time.monotonic())
            with self._cond:
                self._cond.wait(timeout=min(0.2, remaining))

    def message_acknowledge(
        self, caller: CallerContext, payload: AcknowledgeInput
    ) -> dict[str, Any]:
        """Idempotent acknowledgement updating message status and monotonic session cursor."""
        msg = self._load_message(payload.message_id)
        self._require_writer(caller, msg.project_id)
        if msg.recipient_id != caller.client_id and not caller.is_admin:
            raise AuthorizationError("Only the recipient or admin may acknowledge this message.")
        ack_id = f"{msg.message_id}:{caller.client_id}"
        existing = self._db.query_rows(
            f"SELECT * FROM type::thing('{_ACKS}', $aid);",
            {"aid": ack_id},
        )
        if existing:
            return {
                "ack": TunnelAckDTO.model_validate(_clean_row(existing[0])).model_dump(mode="json"),
                "duplicate": True,
                "delivery_status": DeliveryStatus.ACKNOWLEDGED.value,
            }
        now = utc_now()
        sid = payload.session_id or msg.session_id
        ack = TunnelAckDTO(
            ack_id=ack_id,
            message_id=msg.message_id,
            session_id=sid,
            project_id=msg.project_id,
            client_id=caller.client_id,
            sequence_number=msg.sequence_number,
            acknowledged_at=now,
        )
        ack_data = ack.model_dump(mode="json")
        ack_data["acknowledged_at"] = _iso(now)
        self._db.execute_transaction(
            [
                f"UPSERT type::thing('{_ACKS}', $aid) CONTENT $ack",
                f"UPDATE type::thing('{_MESSAGES}', $mid) SET "
                "delivery_status = 'ACKNOWLEDGED', acknowledged_at = $dt",
            ],
            {"aid": ack_id, "ack": ack_data, "mid": msg.message_id, "dt": _iso(now)},
        )
        # Update recipient session's cursor monotonically if caller owns that session.
        if payload.session_id:
            try:
                sess = self._load_session(payload.session_id)
                if (
                    sess.project_id == msg.project_id
                    and (sess.client_id == caller.client_id or caller.is_admin)
                    and msg.sequence_number > sess.last_acknowledged_sequence
                ):
                    sess.last_acknowledged_sequence = msg.sequence_number
                    sess.last_seen = now
                    self._save_session(sess)
            except NotFoundError:
                pass
        log_event(
            _logger,
            logging.INFO,
            "tunnel message acknowledged",
            request_id=caller.request_id,
            project_id=msg.project_id,
            client_id=caller.client_id,
            operation="message_acknowledge",
            result=DeliveryStatus.ACKNOWLEDGED.value,
        )
        return {
            "ack": ack.model_dump(mode="json"),
            "duplicate": False,
            "delivery_status": DeliveryStatus.ACKNOWLEDGED.value,
        }

    def message_status(self, caller: CallerContext, message_id: str) -> dict[str, Any]:
        msg = self._load_message(message_id)
        self._require_project_access(caller, msg.project_id)
        if not caller.is_admin and caller.client_id not in (msg.sender_id, msg.recipient_id):
            raise AuthorizationError("Only sender, recipient, or admin may inspect this message.")
        acks = self._db.query_rows(
            f"SELECT * FROM {_ACKS} WHERE message_id = $mid;",
            {"mid": message_id},
        )
        attempts = self._db.query_rows(
            f"SELECT * FROM {_ATTEMPTS} WHERE message_id = $mid ORDER BY attempt_number ASC;",
            {"mid": message_id},
        )
        return {
            "message": msg.model_dump(mode="json"),
            "acknowledgements": [
                TunnelAckDTO.model_validate(_clean_row(a)).model_dump(mode="json") for a in acks
            ],
            "attempts": [
                TunnelDeliveryAttemptDTO.model_validate(_clean_row(t)).model_dump(mode="json")
                for t in attempts
            ],
        }

    def message_resume(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        session_id: str | None = None,
        after_sequence: int | None = None,
        limit: int = 100,
        seen_message_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Recover unacknowledged non-expired messages ordered strictly by sequence_number."""
        self._require_writer(caller, project_id)
        cursor = after_sequence if after_sequence is not None else 0
        if session_id and after_sequence is None:
            sess = self._load_session(session_id)
            self._require_session_owner_or_admin(caller, sess)
            cursor = sess.last_acknowledged_sequence
        self._expire_messages(project_id)
        rows = self._db.query_rows(
            f"SELECT * FROM {_MESSAGES} "
            "WHERE project_id = $pid AND recipient_id = $rid "
            "AND sequence_number > $cursor "
            "AND delivery_status IN ['QUEUED', 'DELIVERED', 'RETRYING'] "
            "ORDER BY sequence_number ASC LIMIT $lim;",
            {
                "pid": project_id,
                "rid": caller.client_id,
                "cursor": max(0, cursor),
                "lim": max(1, min(limit, 500)),
            },
        )
        seen = set(seen_message_ids or [])
        messages, highest_seq, suppressed = self._deliver_batch(caller, project_id, rows, seen)
        return {
            "messages": messages,
            "resume_cursor": max(cursor, highest_seq),
            "pending_count": len(messages),
            "suppressed_duplicates": suppressed,
        }

    def schedule_retry(
        self, caller: CallerContext, message_id: str, *, error: str = "delivery_failed"
    ) -> TunnelMessageDTO:
        """Move message to RETRYING with exponential backoff, or FAILED when retries exhausted."""
        msg = self._load_message(message_id)
        self._require_writer(caller, msg.project_id)
        msg.retry_count += 1
        msg.last_error = error[:300]
        if msg.retry_count >= msg.max_retries:
            msg.delivery_status = DeliveryStatus.FAILED
            msg.next_retry_at = None
        else:
            msg.delivery_status = DeliveryStatus.RETRYING
            msg.next_retry_at = utc_now() + timedelta(seconds=min(60, 2**msg.retry_count))
        self._db.query_checked(
            f"UPDATE type::thing('{_MESSAGES}', $mid) SET "
            "retry_count = $rc, delivery_status = $st, last_error = $err, next_retry_at = $nr;",
            {
                "mid": msg.message_id,
                "rc": msg.retry_count,
                "st": msg.delivery_status.value,
                "err": msg.last_error,
                "nr": _iso(msg.next_retry_at) if msg.next_retry_at else None,
            },
        )
        self._record_delivery_attempt(msg, msg.recipient_id, msg.delivery_status.value, error)
        self._notify_waiters()
        return msg

    def metrics(self, caller: CallerContext, project_id: str) -> dict[str, Any]:
        self._require_project_access(caller, project_id)
        self._expire_messages(project_id)
        msg_rows = self._db.query_rows(
            f"SELECT delivery_status, count() AS total FROM {_MESSAGES} "
            "WHERE project_id = $pid GROUP BY delivery_status;",
            {"pid": project_id},
        )
        sess_rows = self._db.query_rows(
            f"SELECT session_status, count() AS total FROM {_SESSIONS} "
            "WHERE project_id = $pid GROUP BY session_status;",
            {"pid": project_id},
        )
        return {
            "project_id": project_id,
            "messages_by_status": {
                str(r.get("delivery_status")): int(r.get("total") or 0) for r in msg_rows
            },
            "sessions_by_status": {
                str(r.get("session_status")): int(r.get("total") or 0) for r in sess_rows
            },
            "queue_limit": self._settings.tunnel_max_queue_depth,
            "max_payload_bytes": self._settings.tunnel_max_payload_bytes,
            "heartbeat_timeout_seconds": self._settings.tunnel_heartbeat_timeout_seconds,
        }

    def cleanup_expired(self, caller: CallerContext, project_id: str) -> dict[str, int]:
        """Mark expired messages/sessions and delete expired records (admin or maintainer)."""
        self._require_project_access(caller, project_id)
        if not caller.is_admin and Role.MAINTAINER not in caller.roles:
            raise AuthorizationError("Admin or maintainer role required to purge expired data.")
        expired_now = self._expire_messages(project_id)
        now_iso = _iso(utc_now())
        exp_msgs = self._db.query_rows(
            f"SELECT message_id FROM {_MESSAGES} "
            "WHERE project_id = $pid AND delivery_status = 'EXPIRED';",
            {"pid": project_id},
        )
        self._db.query_checked(
            f"DELETE FROM {_MESSAGES} WHERE project_id = $pid AND delivery_status = 'EXPIRED';",
            {"pid": project_id},
        )
        exp_sess = self._db.query_rows(
            f"SELECT session_id FROM {_SESSIONS} "
            "WHERE project_id = $pid AND (expires_at <= $now OR session_status = 'EXPIRED');",
            {"pid": project_id, "now": now_iso},
        )
        self._db.query_checked(
            f"DELETE FROM {_SESSIONS} "
            "WHERE project_id = $pid AND (expires_at <= $now OR session_status = 'EXPIRED');",
            {"pid": project_id, "now": now_iso},
        )
        return {
            "newly_expired_messages": expired_now,
            "deleted_expired_messages": len(exp_msgs),
            "deleted_expired_sessions": len(exp_sess),
        }
