"""Loopback-only Redis coordinator for presence TTL, leases, Streams, and Pub/Sub wakeups.

All operations degrade gracefully when Redis is disabled, uninstalled, or unreachable —
SurrealDB remains the durable source of truth at all times.
"""

from __future__ import annotations

import contextlib
import json
import logging
from typing import Any
from urllib.parse import urlparse

from ecb.config import Settings

_logger = logging.getLogger("ecb.awareness.redis")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class RedisCoordinator:
    """Thin resilient Redis adapter for Multi-Agent Awareness Layer V0.1."""

    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._enabled = settings.redis_enabled
        self._url = settings.redis_url
        self._timeout = settings.redis_socket_timeout_seconds
        self._presence_ttl = settings.awareness_presence_ttl_seconds
        self._lease_ttl = settings.awareness_lease_ttl_seconds
        self._stream_maxlen = settings.awareness_stream_maxlen
        self._client: Any | None = client
        self._warned_non_loopback = False

    def _is_loopback(self) -> bool:
        parsed = urlparse(self._url)
        return (parsed.hostname or "") in _LOOPBACK_HOSTS

    def _get_client(self) -> Any | None:
        if not self._enabled:
            return None
        if self._client is not None:
            return self._client
        if not self._is_loopback() and not self._warned_non_loopback:
            _logger.warning("Redis URL host is non-loopback; keep Redis private from web agents.")
            self._warned_non_loopback = True
        try:
            import redis
        except ImportError:
            return None
        self._client = redis.Redis.from_url(
            self._url,
            decode_responses=True,
            socket_connect_timeout=self._timeout,
            socket_timeout=self._timeout,
        )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                self._client.close()
            self._client = None

    def health(self) -> dict[str, Any]:
        """Return Redis connectivity status without raising on outage."""
        if not self._enabled:
            return {"enabled": False, "available": False, "mode": "disabled_surrealdb_only"}
        client = self._get_client()
        if client is None:
            return {"enabled": True, "available": False, "mode": "degraded_driver_missing"}
        try:
            ok = bool(client.ping())
            return {
                "enabled": True,
                "available": ok,
                "mode": "healthy" if ok else "degraded_ping_false",
                "loopback_only": self._is_loopback(),
            }
        except Exception as exc:
            return {
                "enabled": True,
                "available": False,
                "mode": "degraded_unreachable",
                "error": type(exc).__name__,
                "loopback_only": self._is_loopback(),
            }

    @staticmethod
    def _presence_key(project_id: str, agent_id: str) -> str:
        return f"circuit:awareness:{project_id}:presence:{agent_id}"

    @staticmethod
    def _stream_key(project_id: str) -> str:
        return f"circuit:awareness:{project_id}:events"

    @staticmethod
    def _channel_key(project_id: str) -> str:
        return f"circuit:awareness:{project_id}:wakeup"

    @staticmethod
    def _lease_key(project_id: str, task_id: str) -> str:
        return f"circuit:awareness:{project_id}:lease:{task_id}"

    def set_presence(
        self,
        project_id: str,
        agent_id: str,
        data: dict[str, Any],
        *,
        ttl_seconds: int | None = None,
    ) -> bool:
        """Set expiring advisory presence TTL key. Returns False if Redis is degraded."""
        client = self._get_client()
        if client is None:
            return False
        ttl = ttl_seconds or self._presence_ttl
        try:
            client.set(
                self._presence_key(project_id, agent_id),
                json.dumps(data, default=str),
                ex=ttl,
            )
            return True
        except Exception:
            return False

    def get_presence(self, project_id: str, agent_id: str) -> dict[str, Any] | None:
        """Fetch live advisory presence entry; returns None when expired or Redis down."""
        client = self._get_client()
        if client is None:
            return None
        try:
            raw = client.get(self._presence_key(project_id, agent_id))
            if not raw:
                return None
            return dict(json.loads(raw))
        except Exception:
            return None

    def acquire_lease(
        self,
        project_id: str,
        task_id: str,
        agent_id: str,
        *,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Acquire a short-lived advisory task lease using atomic SET NX EX."""
        client = self._get_client()
        if client is None:
            return {"acquired": False, "degraded": True, "reason": "redis_unavailable"}
        ttl = ttl_seconds or self._lease_ttl
        key = self._lease_key(project_id, task_id)
        try:
            acquired = bool(client.set(key, agent_id, nx=True, ex=ttl))
            holder = agent_id if acquired else client.get(key)
            return {
                "acquired": acquired,
                "degraded": False,
                "task_id": task_id,
                "holder_agent_id": holder,
                "ttl_seconds": ttl,
            }
        except Exception as exc:
            return {"acquired": False, "degraded": True, "reason": type(exc).__name__}

    def publish_event(self, project_id: str, event: dict[str, Any]) -> str | None:
        """Append canonical event to Redis Stream (`XADD`) and send wakeup Pub/Sub signal."""
        client = self._get_client()
        if client is None:
            return None
        try:
            fields = {
                "event_id": str(event["event_id"]),
                "sequence_number": str(event["sequence_number"]),
                "event_type": str(event["event_type"]),
                "actor_agent_id": str(event["actor_agent_id"]),
                "payload": json.dumps(event, default=str),
            }
            stream_id = str(
                client.xadd(
                    self._stream_key(project_id),
                    fields,
                    maxlen=self._stream_maxlen,
                    approximate=True,
                )
            )
            # Pub/Sub is notification-only, never authoritative.
            with contextlib.suppress(Exception):
                client.publish(
                    self._channel_key(project_id),
                    json.dumps(
                        {
                            "event_id": event["event_id"],
                            "sequence_number": event["sequence_number"],
                            "event_type": event["event_type"],
                        }
                    ),
                )
            return stream_id
        except Exception:
            return None

    def read_events_since(
        self, project_id: str, *, after_sequence: int = 0, limit: int = 100
    ) -> list[dict[str, Any]] | None:
        """Read ordered events from Redis Stream; returns None if Redis is unavailable."""
        client = self._get_client()
        if client is None:
            return None
        try:
            entries = client.xrange(self._stream_key(project_id), min="-", max="+")
        except Exception:
            return None
        results: list[dict[str, Any]] = []
        for _stream_id, fields in entries:
            try:
                seq = int(fields.get("sequence_number", 0))
            except ValueError:
                continue
            if seq <= after_sequence:
                continue
            raw_payload = fields.get("payload")
            if not raw_payload:
                continue
            evt = dict(json.loads(raw_payload))
            results.append(evt)
            if len(results) >= limit:
                break
        return results
