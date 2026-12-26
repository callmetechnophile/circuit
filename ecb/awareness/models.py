"""Domain models, validation, and secret redaction for Multi-Agent Awareness Layer V0.1."""

from __future__ import annotations

import json
import re
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-proj-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"\becb_key_[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
)


def redact_secrets(value: Any) -> Any:
    """Recursively redact credential/token patterns before persistence or Redis broadcast."""
    if isinstance(value, str):
        cleaned = value
        for pat in _SECRET_PATTERNS:
            cleaned = pat.sub("[REDACTED]", cleaned)
        return cleaned
    if isinstance(value, dict):
        return {str(k): redact_secrets(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_secrets(v) for v in value]
    return value


def json_byte_size(data: Any) -> int:
    """Compute canonical UTF-8 JSON size for payload enforcement."""
    return len(json.dumps(data, separators=(",", ":"), default=str).encode("utf-8"))


class AgentStatus(StrEnum):
    """Self-reported agent execution status."""

    IDLE = "idle"
    WORKING = "working"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    DISCONNECTED = "disconnected"


class AwarenessEventType(StrEnum):
    """Versioned awareness event types persisted in SurrealDB & relayed to Redis Streams."""

    AGENT_REGISTERED = "agent.registered"
    AGENT_HEARTBEAT = "agent.heartbeat"
    AGENT_PROGRESS_UPDATED = "agent.progress.updated"
    FINDING_PUBLISHED = "finding.published"
    TASK_LEASE_ACQUIRED = "task.lease.acquired"


class AgentIdentityDTO(BaseModel):
    """Project-scoped agent identity stored in SurrealDB (`agent_identities`)."""

    model_config = ConfigDict(extra="ignore")

    project_id: str
    agent_id: str
    display_name: str
    provider: str = "unknown"
    model_label: str = ""
    role: str = "agent"
    capabilities: list[str] = Field(default_factory=list)
    client_id: str
    session_id: str | None = None
    permissions: list[str] = Field(default_factory=list)
    trust_label: str = "self_reported_metadata"
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class AgentProgressDTO(BaseModel):
    """Latest durable self-reported progress for an agent (`agent_progress`)."""

    model_config = ConfigDict(extra="ignore")

    project_id: str
    agent_id: str
    client_id: str
    status: AgentStatus = AgentStatus.IDLE
    task_id: str | None = None
    summary: str = ""
    current_activity: str = ""
    blocker: str | None = None
    artifacts: list[str] = Field(default_factory=list)
    trust_label: str = "self_reported"
    updated_at: datetime


class AwarenessEventDTO(BaseModel):
    """Durable project-scoped awareness event / outbox entry (`awareness_events`)."""

    model_config = ConfigDict(extra="ignore")

    event_id: str
    project_id: str
    sequence_number: int
    event_type: AwarenessEventType
    actor_agent_id: str
    actor_client_id: str
    schema_version: str = "1.0"
    correlation_id: str | None = None
    idempotency_key: str
    payload: dict[str, Any] = Field(default_factory=dict)
    relayed_to_redis: bool = False
    redis_stream_id: str | None = None
    relay_attempts: int = 0
    last_relay_error: str | None = None
    created_at: datetime


class AwarenessFindingDTO(BaseModel):
    """Append-only attributed finding preserving conflicts (`awareness_findings`)."""

    model_config = ConfigDict(extra="ignore")

    finding_id: str
    project_id: str
    topic: str
    summary: str
    evidence_refs: list[str] = Field(default_factory=list)
    author_agent_id: str
    author_client_id: str
    confidence: str = "reported"
    correlation_id: str | None = None
    trust_label: str = "self_reported"
    created_at: datetime


class AgentRegisterInput(BaseModel):
    project_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=128)
    provider: str = Field(default="unknown", max_length=64)
    model_label: str = Field(default="", max_length=128)
    role: str = Field(default="agent", max_length=64)
    capabilities: list[str] = Field(default_factory=list)
    session_id: str | None = None
    permissions: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProgressPublishInput(BaseModel):
    project_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1, max_length=128)
    status: AgentStatus
    task_id: str | None = Field(default=None, max_length=128)
    summary: str = Field(default="", max_length=1000)
    current_activity: str = Field(default="", max_length=500)
    blocker: str | None = Field(default=None, max_length=500)
    artifacts: list[str] = Field(default_factory=list)
    correlation_id: str | None = Field(default=None, max_length=128)
    idempotency_key: str | None = Field(default=None, max_length=128)


class FindingPublishInput(BaseModel):
    project_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1, max_length=128)
    topic: str = Field(min_length=1, max_length=128)
    summary: str = Field(min_length=1, max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list)
    confidence: str = Field(default="reported", max_length=32)
    correlation_id: str | None = Field(default=None, max_length=128)
    idempotency_key: str | None = Field(default=None, max_length=128)
