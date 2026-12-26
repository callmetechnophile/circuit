"""Multi-Agent Awareness Layer V0.1 application service.

SurrealDB is the durable source of truth (registry, latest progress, outbox events, findings).
Redis is the real-time coordination layer (presence TTL, short-lived leases, Streams, Pub/Sub).
Stale presence NEVER mutates task status or implies failure/completion.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from typing import Any

from adapters.surrealdb.client import SurrealDatabase
from ecb.awareness.models import (
    AgentIdentityDTO,
    AgentProgressDTO,
    AgentRegisterInput,
    AwarenessEventDTO,
    AwarenessEventType,
    AwarenessFindingDTO,
    FindingPublishInput,
    ProgressPublishInput,
    json_byte_size,
    redact_secrets,
)
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, DomainError, NotFoundError
from ecb.domain.models import new_uuid, utc_now
from ecb.logging import log_event
from ecb.security.context import CallerContext

_logger = logging.getLogger("ecb.awareness")

_IDENTITIES = "agent_identities"
_PROGRESS = "agent_progress"
_EVENTS = "awareness_events"
_FINDINGS = "awareness_findings"
_COUNTERS = "tunnel_counters"  # Reuse proven atomic counter table with distinct key prefix


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out.pop("id", None)
    return out


class AwarenessService:
    """Shared Multi-Agent Awareness Layer V0.1 service wired into ServiceContainer."""

    def __init__(
        self,
        settings: Settings,
        surreal_db: SurrealDatabase,
        redis_coord: RedisCoordinator | None = None,
    ) -> None:
        self._settings = settings
        self._db = surreal_db
        self._redis = redis_coord or RedisCoordinator(settings)
        self._seq_lock = threading.RLock()

    def close(self) -> None:
        self._redis.close()

    @staticmethod
    def _require_project_access(caller: CallerContext, project_id: str) -> None:
        if not caller.can_access_project(project_id):
            raise AuthorizationError(
                f"Client '{caller.client_id}' is not authorized for project '{project_id}'."
            )

    @staticmethod
    def _require_writer(caller: CallerContext, project_id: str) -> None:
        AwarenessService._require_project_access(caller, project_id)
        if caller.is_admin:
            return
        if not caller.roles or caller.roles == frozenset({Role.READER}):
            raise AuthorizationError("Read-only clients cannot publish awareness updates.")

    def _validate_size(self, data: Any) -> None:
        size = json_byte_size(data)
        limit = self._settings.awareness_max_payload_bytes
        if size > limit:
            raise DomainError(
                f"Awareness payload size ({size} bytes) exceeds limit ({limit} bytes).",
                code="PAYLOAD_TOO_LARGE",
            )

    def _next_sequence(self, project_id: str) -> int:
        counter_id = f"awareness:{project_id}"
        with self._seq_lock:
            results = self._db.execute_transaction(
                [
                    f"UPSERT type::thing('{_COUNTERS}', $cid) SET seq += 1 RETURN AFTER",
                ],
                {"cid": counter_id},
            )
            if results and isinstance(results[0], list) and results[0]:
                return int(results[0][0]["seq"])
            if results and isinstance(results[0], dict) and "seq" in results[0]:
                return int(results[0]["seq"])
            raise RuntimeError(f"Failed to allocate awareness sequence for '{project_id}'.")

    def _emit_event(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        actor_agent_id: str,
        event_type: AwarenessEventType,
        payload: dict[str, Any],
        correlation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[AwarenessEventDTO, bool]:
        redacted_payload = redact_secrets(payload)
        self._validate_size(redacted_payload)
        idem = (idempotency_key or new_uuid()).strip()

        existing = self._db.query_rows(
            f"SELECT * FROM {_EVENTS} WHERE project_id = $pid "
            "AND actor_client_id = $cid AND idempotency_key = $ik LIMIT 1;",
            {"pid": project_id, "cid": caller.client_id, "ik": idem},
        )
        if existing:
            return AwarenessEventDTO.model_validate(_clean_row(existing[0])), True

        now = utc_now()
        seq = self._next_sequence(project_id)
        event = AwarenessEventDTO(
            event_id=new_uuid(),
            project_id=project_id,
            sequence_number=seq,
            event_type=event_type,
            actor_agent_id=actor_agent_id,
            actor_client_id=caller.client_id,
            schema_version="1.0",
            correlation_id=correlation_id,
            idempotency_key=idem,
            payload=redacted_payload,
            relayed_to_redis=False,
            redis_stream_id=None,
            relay_attempts=0,
            last_relay_error=None,
            created_at=now,
        )
        data = event.model_dump(mode="json")
        data["created_at"] = _iso(now)
        self._db.query_checked(
            f"UPSERT type::thing('{_EVENTS}', $eid) CONTENT $data;",
            {"eid": event.event_id, "data": data},
        )

        # Best-effort immediate relay to Redis Streams; outbox stays un-relayed on outage.
        stream_id = self._redis.publish_event(project_id, data)
        event.relay_attempts = 1
        if stream_id is not None:
            event.relayed_to_redis = True
            event.redis_stream_id = stream_id
            self._db.query_checked(
                f"UPDATE type::thing('{_EVENTS}', $eid) SET relayed_to_redis = true, "
                "redis_stream_id = $sid, relay_attempts = 1, last_relay_error = NONE;",
                {"eid": event.event_id, "sid": stream_id},
            )
        else:
            event.last_relay_error = "redis_unavailable"
            self._db.query_checked(
                f"UPDATE type::thing('{_EVENTS}', $eid) SET relay_attempts = 1, "
                "last_relay_error = 'redis_unavailable';",
                {"eid": event.event_id},
            )
        return event, False

    def _require_agent(self, project_id: str, agent_id: str) -> AgentIdentityDTO:
        doc_id = f"{project_id}:{agent_id}"
        rows = self._db.query_rows(
            f"SELECT * FROM type::thing('{_IDENTITIES}', $did);",
            {"did": doc_id},
        )
        if not rows:
            raise NotFoundError(
                f"Agent '{agent_id}' is not registered in project '{project_id}'."
            )
        return AgentIdentityDTO.model_validate(_clean_row(rows[0]))

    def register_agent(
        self, caller: CallerContext, payload: AgentRegisterInput
    ) -> dict[str, Any]:
        """Register or update a project-scoped agent identity (distinct from session_id)."""
        self._require_writer(caller, payload.project_id)
        now = utc_now()
        doc_id = f"{payload.project_id}:{payload.agent_id}"
        existing_rows = self._db.query_rows(
            f"SELECT * FROM type::thing('{_IDENTITIES}', $did);",
            {"did": doc_id},
        )
        if existing_rows:
            existing = AgentIdentityDTO.model_validate(_clean_row(existing_rows[0]))
            if existing.client_id != caller.client_id and not caller.is_admin:
                raise AuthorizationError(
                    f"Agent '{payload.agent_id}' is owned by client '{existing.client_id}'."
                )
            created_at = existing.created_at
        else:
            created_at = now

        redacted_meta = redact_secrets(payload.metadata)
        self._validate_size(redacted_meta)
        identity = AgentIdentityDTO(
            project_id=payload.project_id,
            agent_id=payload.agent_id,
            display_name=redact_secrets(payload.display_name),
            provider=payload.provider,
            model_label=payload.model_label,
            role=payload.role,
            capabilities=list(payload.capabilities),
            client_id=caller.client_id,
            session_id=payload.session_id,
            permissions=list(payload.permissions),
            metadata=redacted_meta,
            created_at=created_at,
            updated_at=now,
        )
        data = identity.model_dump(mode="json")
        data["created_at"] = _iso(created_at)
        data["updated_at"] = _iso(now)
        self._db.query_checked(
            f"UPSERT type::thing('{_IDENTITIES}', $did) CONTENT $data;",
            {"did": doc_id, "data": data},
        )
        presence_ok = self._redis.set_presence(
            payload.project_id,
            payload.agent_id,
            {
                "agent_id": payload.agent_id,
                "client_id": caller.client_id,
                "last_seen": _iso(now),
                "session_id": payload.session_id,
            },
        )
        event, _dup = self._emit_event(
            caller,
            project_id=payload.project_id,
            actor_agent_id=payload.agent_id,
            event_type=AwarenessEventType.AGENT_REGISTERED,
            payload={
                "agent_id": payload.agent_id,
                "display_name": identity.display_name,
                "provider": identity.provider,
                "role": identity.role,
            },
        )
        log_event(
            _logger,
            logging.INFO,
            "agent registered",
            request_id=caller.request_id,
            project_id=payload.project_id,
            client_id=caller.client_id,
            operation="agent_register",
            result="ok",
        )
        return {
            "agent": identity.model_dump(mode="json"),
            "presence_cached": presence_ok,
            "event": event.model_dump(mode="json"),
        }

    def heartbeat_agent(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        agent_id: str,
        session_id: str | None = None,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Refresh advisory Redis TTL presence without modifying durable task status."""
        self._require_writer(caller, project_id)
        identity = self._require_agent(project_id, agent_id)
        if identity.client_id != caller.client_id and not caller.is_admin:
            raise AuthorizationError(
                f"Client '{caller.client_id}' cannot heartbeat agent owned by "
                f"'{identity.client_id}'."
            )
        now = utc_now()
        ttl = ttl_seconds or self._settings.awareness_presence_ttl_seconds
        ok = self._redis.set_presence(
            project_id,
            agent_id,
            {
                "agent_id": agent_id,
                "client_id": caller.client_id,
                "last_seen": _iso(now),
                "session_id": session_id or identity.session_id,
            },
            ttl_seconds=ttl,
        )
        return {
            "project_id": project_id,
            "agent_id": agent_id,
            "presence_status": "online" if ok else "degraded_redis_unavailable",
            "last_seen": _iso(now),
            "ttl_seconds": ttl,
        }

    def publish_progress(
        self, caller: CallerContext, payload: ProgressPublishInput
    ) -> dict[str, Any]:
        """Durably write self-reported progress to SurrealDB + outbox, then relay to Redis."""
        self._require_writer(caller, payload.project_id)
        identity = self._require_agent(payload.project_id, payload.agent_id)
        if identity.client_id != caller.client_id and not caller.is_admin:
            raise AuthorizationError(
                f"Client '{caller.client_id}' cannot update agent owned by '{identity.client_id}'."
            )
        doc_id = f"{payload.project_id}:{payload.agent_id}"
        # Check idempotency BEFORE mutating durable agent_progress so duplicate retries
        # never silently overwrite the original progress or clear its blocker.
        if payload.idempotency_key:
            idem = payload.idempotency_key.strip()
            existing_evt = self._db.query_rows(
                f"SELECT * FROM {_EVENTS} WHERE project_id = $pid "
                "AND actor_client_id = $cid AND idempotency_key = $ik LIMIT 1;",
                {"pid": payload.project_id, "cid": caller.client_id, "ik": idem},
            )
            if existing_evt:
                evt_dto = AwarenessEventDTO.model_validate(_clean_row(existing_evt[0]))
                prog_rows = self._db.query_rows(
                    f"SELECT * FROM type::thing('{_PROGRESS}', $did);",
                    {"did": doc_id},
                )
                existing_prog = (
                    AgentProgressDTO.model_validate(_clean_row(prog_rows[0])).model_dump(
                        mode="json"
                    )
                    if prog_rows
                    else dict(evt_dto.payload)
                )
                return {
                    "progress": existing_prog,
                    "event": evt_dto.model_dump(mode="json"),
                    "duplicate": True,
                }
        now = utc_now()
        summary = redact_secrets(payload.summary)
        activity = redact_secrets(payload.current_activity)
        blocker = redact_secrets(payload.blocker) if payload.blocker is not None else None
        artifacts = redact_secrets(list(payload.artifacts))
        self._validate_size(
            {
                "summary": summary,
                "current_activity": activity,
                "blocker": blocker,
                "artifacts": artifacts,
            }
        )
        prog = AgentProgressDTO(
            project_id=payload.project_id,
            agent_id=payload.agent_id,
            client_id=caller.client_id,
            status=payload.status,
            task_id=payload.task_id,
            summary=summary,
            current_activity=activity,
            blocker=blocker,
            artifacts=artifacts,
            trust_label="self_reported",
            updated_at=now,
        )
        data = prog.model_dump(mode="json")
        data["updated_at"] = _iso(now)
        self._db.query_checked(
            f"UPSERT type::thing('{_PROGRESS}', $did) CONTENT $data;",
            {"did": doc_id, "data": data},
        )
        # Advisory presence refresh best-effort
        self._redis.set_presence(
            payload.project_id,
            payload.agent_id,
            {
                "agent_id": payload.agent_id,
                "client_id": caller.client_id,
                "last_seen": _iso(now),
                "session_id": identity.session_id,
            },
        )
        event, duplicate = self._emit_event(
            caller,
            project_id=payload.project_id,
            actor_agent_id=payload.agent_id,
            event_type=AwarenessEventType.AGENT_PROGRESS_UPDATED,
            payload=data,
            correlation_id=payload.correlation_id or payload.task_id,
            idempotency_key=payload.idempotency_key,
        )
        return {
            "progress": prog.model_dump(mode="json"),
            "event": event.model_dump(mode="json"),
            "duplicate": duplicate,
        }

    def publish_finding(
        self, caller: CallerContext, payload: FindingPublishInput
    ) -> dict[str, Any]:
        """Publish append-only attributed finding (conflicting findings stay separate)."""
        self._require_writer(caller, payload.project_id)
        identity = self._require_agent(payload.project_id, payload.agent_id)
        if identity.client_id != caller.client_id and not caller.is_admin:
            raise AuthorizationError(
                f"Client '{caller.client_id}' cannot publish findings as agent "
                f"'{payload.agent_id}'."
            )
        now = utc_now()
        finding = AwarenessFindingDTO(
            finding_id=new_uuid(),
            project_id=payload.project_id,
            topic=redact_secrets(payload.topic),
            summary=redact_secrets(payload.summary),
            evidence_refs=redact_secrets(list(payload.evidence_refs)),
            author_agent_id=payload.agent_id,
            author_client_id=caller.client_id,
            confidence=payload.confidence,
            correlation_id=payload.correlation_id,
            trust_label="self_reported",
            created_at=now,
        )
        data = finding.model_dump(mode="json")
        self._validate_size(data)
        data["created_at"] = _iso(now)
        self._db.query_checked(
            f"CREATE type::thing('{_FINDINGS}', $fid) CONTENT $data;",
            {"fid": finding.finding_id, "data": data},
        )
        event, duplicate = self._emit_event(
            caller,
            project_id=payload.project_id,
            actor_agent_id=payload.agent_id,
            event_type=AwarenessEventType.FINDING_PUBLISHED,
            payload=data,
            correlation_id=payload.correlation_id,
            idempotency_key=payload.idempotency_key,
        )
        return {
            "finding": finding.model_dump(mode="json"),
            "event": event.model_dump(mode="json"),
            "duplicate": duplicate,
        }

    def list_agents(self, caller: CallerContext, project_id: str) -> list[dict[str, Any]]:
        """List registered agents with live/stale advisory presence (never mutating task status)."""
        self._require_project_access(caller, project_id)
        id_rows = self._db.query_rows(
            f"SELECT * FROM {_IDENTITIES} WHERE project_id = $pid ORDER BY agent_id ASC;",
            {"pid": project_id},
        )
        prog_rows = self._db.query_rows(
            f"SELECT * FROM {_PROGRESS} WHERE project_id = $pid;",
            {"pid": project_id},
        )
        prog_by_agent = {
            str(r["agent_id"]): AgentProgressDTO.model_validate(_clean_row(r)).model_dump(
                mode="json"
            )
            for r in prog_rows
        }
        redis_health = self._redis.health()
        out: list[dict[str, Any]] = []
        for row in id_rows:
            ident = AgentIdentityDTO.model_validate(_clean_row(row))
            presence = self._redis.get_presence(project_id, ident.agent_id)
            if not redis_health.get("available"):
                presence_status = "unknown_redis_degraded"
            elif presence is not None:
                presence_status = "online"
            else:
                presence_status = "stale"
            out.append(
                {
                    "agent": ident.model_dump(mode="json"),
                    "presence_status": presence_status,
                    "presence": presence,
                    # Durable self-reported progress is preserved even when presence is stale.
                    "progress": prog_by_agent.get(ident.agent_id),
                }
            )
        return out

    def get_snapshot(
        self, caller: CallerContext, project_id: str, *, findings_limit: int = 20
    ) -> dict[str, Any]:
        """Return consolidated project awareness snapshot plus current durable event cursor."""
        self._require_project_access(caller, project_id)
        agents = self.list_agents(caller, project_id)
        active_tasks = [
            {
                "agent_id": a["agent"]["agent_id"],
                "task_id": a["progress"]["task_id"],
                "status": a["progress"]["status"],
                "presence_status": a["presence_status"],
                "summary": a["progress"]["summary"],
                "updated_at": a["progress"]["updated_at"],
            }
            for a in agents
            if a["progress"] and a["progress"].get("task_id")
        ]
        blockers = [
            {
                "agent_id": a["agent"]["agent_id"],
                "task_id": a["progress"].get("task_id"),
                "blocker": a["progress"]["blocker"],
                "updated_at": a["progress"]["updated_at"],
            }
            for a in agents
            if a["progress"] and a["progress"].get("blocker")
        ]
        finding_rows = self._db.query_rows(
            f"SELECT * FROM {_FINDINGS} WHERE project_id = $pid "
            "ORDER BY created_at DESC LIMIT $lim;",
            {"pid": project_id, "lim": max(1, min(findings_limit, 200))},
        )
        findings = [
            AwarenessFindingDTO.model_validate(_clean_row(r)).model_dump(mode="json")
            for r in finding_rows
        ]
        seq_rows = self._db.query_rows(
            f"SELECT sequence_number FROM {_EVENTS} WHERE project_id = $pid "
            "ORDER BY sequence_number DESC LIMIT 1;",
            {"pid": project_id},
        )
        cursor = int(seq_rows[0]["sequence_number"]) if seq_rows else 0
        unrelayed_rows = self._db.query_rows(
            f"SELECT count() AS c FROM {_EVENTS} WHERE project_id = $pid "
            "AND relayed_to_redis = false GROUP ALL;",
            {"pid": project_id},
        )
        unrelayed = int(unrelayed_rows[0]["c"]) if unrelayed_rows else 0
        return {
            "project_id": project_id,
            "cursor": cursor,
            "unrelayed_events": unrelayed,
            "redis": self._redis.health(),
            "agents": agents,
            "active_tasks": active_tasks,
            "blockers": blockers,
            "recent_findings": findings,
        }

    def relay_pending_events(
        self, caller: CallerContext, project_id: str, *, limit: int = 200
    ) -> dict[str, Any]:
        """Catch up un-relayed SurrealDB outbox events into Redis Streams after an outage."""
        self._require_writer(caller, project_id)
        rows = self._db.query_rows(
            f"SELECT * FROM {_EVENTS} WHERE project_id = $pid "
            "AND relayed_to_redis = false ORDER BY sequence_number ASC LIMIT $lim;",
            {"pid": project_id, "lim": max(1, min(limit, 500))},
        )
        relayed = 0
        failed = 0
        for row in rows:
            evt = AwarenessEventDTO.model_validate(_clean_row(row))
            data = evt.model_dump(mode="json")
            data["created_at"] = _iso(evt.created_at)
            stream_id = self._redis.publish_event(project_id, data)
            attempts = evt.relay_attempts + 1
            if stream_id is not None:
                self._db.query_checked(
                    f"UPDATE type::thing('{_EVENTS}', $eid) SET relayed_to_redis = true, "
                    "redis_stream_id = $sid, relay_attempts = $att, last_relay_error = NONE;",
                    {"eid": evt.event_id, "sid": stream_id, "att": attempts},
                )
                relayed += 1
            else:
                self._db.query_checked(
                    f"UPDATE type::thing('{_EVENTS}', $eid) SET relay_attempts = $att, "
                    "last_relay_error = 'redis_unavailable';",
                    {"eid": evt.event_id, "att": attempts},
                )
                failed += 1
        return {
            "project_id": project_id,
            "scanned": len(rows),
            "relayed": relayed,
            "failed": failed,
            "redis": self._redis.health(),
        }

    def replay_events(
        self,
        caller: CallerContext,
        project_id: str,
        *,
        after_cursor: int = 0,
        limit: int = 100,
        seen_event_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Replay ordered events from Redis Streams, falling back cleanly to SurrealDB."""
        self._require_project_access(caller, project_id)
        safe_limit = max(1, min(limit, 500))
        after = max(0, after_cursor)
        source = "redis_stream"
        raw_events = self._redis.read_events_since(
            project_id, after_sequence=after, limit=safe_limit
        )
        # Check durable head in SurrealDB; fall back if Redis is down or missing retained head.
        surreal_rows = self._db.query_rows(
            f"SELECT * FROM {_EVENTS} WHERE project_id = $pid "
            "AND sequence_number > $after ORDER BY sequence_number ASC LIMIT $lim;",
            {"pid": project_id, "after": after, "lim": safe_limit},
        )
        surreal_events = [
            AwarenessEventDTO.model_validate(_clean_row(r)).model_dump(mode="json")
            for r in surreal_rows
        ]
        if raw_events is None or (len(surreal_events) > len(raw_events)):
            events_in = surreal_events
            source = "surrealdb_fallback"
        else:
            events_in = raw_events

        seen = set(seen_event_ids or [])
        delivered: list[dict[str, Any]] = []
        suppressed = 0
        highest = after
        for evt in events_in:
            seq = int(evt.get("sequence_number", 0))
            highest = max(highest, seq)
            eid = str(evt.get("event_id", ""))
            if eid in seen:
                suppressed += 1
                continue
            seen.add(eid)
            delivered.append(evt)
        return {
            "project_id": project_id,
            "source": source,
            "events": delivered,
            "cursor": highest,
            "count": len(delivered),
            "suppressed_duplicates": suppressed,
        }

    def health(self, caller: CallerContext, project_id: str) -> dict[str, Any]:
        self._require_project_access(caller, project_id)
        return {
            "project_id": project_id,
            "surrealdb": "ok" if self._db.health_check() else "unreachable",
            "redis": self._redis.health(),
        }
