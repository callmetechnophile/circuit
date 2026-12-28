"""Isolated `cuprum:*` Redis namespace cache & lease helper.

CRITICAL: Never reads, writes, or overwrites CIRCUIT's `circuit:awareness:{project_id}:*`
keys. Stores only compact metadata, SHA-256 pointers, and short-TTL leases (large binary
artifacts remain on Cuprum's content-addressed disk cache). Degrades gracefully when Redis
is disabled, uninstalled, or unreachable.
"""

from __future__ import annotations

import contextlib
import json
import logging
from typing import Any
from urllib.parse import urlparse

from adapters.cuprum.models import bound_and_redact
from ecb.config import Settings

_logger = logging.getLogger("ecb.cuprum.cache")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class CuprumRedisCache:
    """Strictly namespaced `cuprum:*` Redis cache & lease coordinator."""

    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._enabled = settings.redis_enabled
        self._url = settings.redis_url
        self._timeout = settings.redis_socket_timeout_seconds
        self._client: Any | None = client
        self._warned_non_loopback = False

    @staticmethod
    def tool_key(tool_id: str, key: str) -> str:
        return f"cuprum:tool:{tool_id}:{key}"

    @staticmethod
    def sim_key(sha256_hex: str) -> str:
        return f"cuprum:sim:{sha256_hex.lower()}"

    @staticmethod
    def agent_key(run_id: str, key: str) -> str:
        return f"cuprum:agent:{run_id}:{key}"

    @staticmethod
    def agent_lease_key(run_id: str) -> str:
        return f"cuprum:agent:{run_id}:lease"

    @staticmethod
    def circuit_key(project_id: str, key: str) -> str:
        return f"cuprum:circuit:{project_id}:{key}"

    @staticmethod
    def admin_key(request_id: str) -> str:
        return f"cuprum:admin:{request_id}"

    @staticmethod
    def _assert_cuprum_prefix(key: str) -> None:
        if not key.startswith("cuprum:"):
            raise ValueError(
                f"Namespace isolation violation: refusing to touch non-cuprum key '{key}'."
            )

    def _is_loopback(self) -> bool:
        return (urlparse(self._url).hostname or "") in _LOOPBACK_HOSTS

    def _get_client(self) -> Any | None:
        if not self._enabled:
            return None
        if self._client is not None:
            return self._client
        if not self._is_loopback() and not self._warned_non_loopback:
            _logger.warning("Cuprum Redis URL is non-loopback; keep Redis private.")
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

    def get_json(self, key: str) -> dict[str, Any] | None:
        self._assert_cuprum_prefix(key)
        client = self._get_client()
        if client is None:
            return None
        try:
            raw = client.get(key)
            if not raw:
                return None
            data = json.loads(raw)
            return dict(data) if isinstance(data, dict) else {"value": data}
        except Exception:
            return None

    def set_json(self, key: str, value: dict[str, Any], *, ttl_seconds: int) -> bool:
        self._assert_cuprum_prefix(key)
        client = self._get_client()
        if client is None:
            return False
        # Store only compact metadata / pointers (never large binaries)
        safe = bound_and_redact(value, max_bytes=8192)
        try:
            client.set(key, json.dumps(safe, default=str), ex=max(1, ttl_seconds))
            return True
        except Exception:
            return False

    def get_sim_cache(self, sha256_hex: str) -> dict[str, Any] | None:
        return self.get_json(self.sim_key(sha256_hex))

    def set_sim_cache(
        self, sha256_hex: str, metadata: dict[str, Any], *, ttl_seconds: int | None = None
    ) -> bool:
        return self.set_json(
            self.sim_key(sha256_hex),
            metadata,
            ttl_seconds=ttl_seconds or self._settings.cuprum_sim_cache_ttl_seconds,
        )

    def acquire_run_lease(
        self, run_id: str, holder: str, *, ttl_seconds: int | None = None
    ) -> dict[str, Any]:
        """Acquire atomic `SET NX EX` dedupe lease under `cuprum:agent:{run_id}:lease`."""
        key = self.agent_lease_key(run_id)
        self._assert_cuprum_prefix(key)
        client = self._get_client()
        if client is None:
            return {"acquired": True, "degraded": True, "key": key, "holder": holder}
        ttl = ttl_seconds or self._settings.cuprum_lease_ttl_seconds
        try:
            ok = bool(client.set(key, holder, nx=True, ex=ttl))
            current = holder if ok else client.get(key)
            return {
                "acquired": ok,
                "degraded": False,
                "key": key,
                "holder": str(current) if current is not None else None,
            }
        except Exception as exc:
            return {
                "acquired": True,
                "degraded": True,
                "key": key,
                "holder": holder,
                "error": type(exc).__name__,
            }

    def release_run_lease(self, run_id: str) -> bool:
        key = self.agent_lease_key(run_id)
        self._assert_cuprum_prefix(key)
        client = self._get_client()
        if client is None:
            return False
        try:
            client.delete(key)
            return True
        except Exception:
            return False
