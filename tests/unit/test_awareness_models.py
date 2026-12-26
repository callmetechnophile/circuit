"""Unit tests for Multi-Agent Awareness Layer V0.1 models, redaction, and Redis fallback."""

from __future__ import annotations

from ecb.awareness.models import (
    AgentStatus,
    json_byte_size,
    redact_secrets,
)
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.config import Settings


def test_redact_secrets_strips_tokens_and_private_keys() -> None:
    payload = {
        "summary": "Used key sk-proj-abc123def456ghi789 and ghp_0123456789abcdef0123",
        "nested": [
            "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
            "local ecb_key_secretvalue123456",
            "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
        ],
        "safe": "normal progress text",
    }
    cleaned = redact_secrets(payload)
    dumped = str(cleaned)
    assert "sk-proj-" not in dumped
    assert "ghp_" not in dumped
    assert "eyJhbGci" not in dumped
    assert "ecb_key_" not in dumped
    assert "BEGIN RSA PRIVATE KEY" not in dumped
    assert cleaned["safe"] == "normal progress text"
    assert json_byte_size(cleaned) > 0


def test_agent_status_enum_matches_spec() -> None:
    assert {s.value for s in AgentStatus} == {
        "idle",
        "working",
        "blocked",
        "completed",
        "disconnected",
    }


def test_redis_coordinator_degrades_cleanly_when_disabled_or_unreachable() -> None:
    disabled = RedisCoordinator(Settings(redis_enabled=False))
    h1 = disabled.health()
    assert h1["available"] is False
    assert h1["mode"] == "disabled_surrealdb_only"
    assert disabled.set_presence("p", "a", {"x": 1}) is False
    assert disabled.get_presence("p", "a") is None
    assert disabled.publish_event("p", {"event_id": "1", "sequence_number": 1}) is None
    assert disabled.read_events_since("p") is None
    assert disabled.acquire_lease("p", "t", "a")["degraded"] is True

    unreachable = RedisCoordinator(
        Settings(
            redis_enabled=True,
            redis_url="redis://127.0.0.1:6399/0",
            redis_socket_timeout_seconds=0.1,
        )
    )
    h2 = unreachable.health()
    assert h2["available"] is False
    # `redis` is an optional extra: environments without it report degraded_driver_missing.
    assert h2["mode"] in {"degraded_unreachable", "degraded_driver_missing"}
    assert unreachable.publish_event("p", {"event_id": "1", "sequence_number": 1}) is None
    unreachable.close()
