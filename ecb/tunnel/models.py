"""Domain models and enumerations for CIRCUIT Continuous Bidirectional Tunnel V0.1."""

from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SessionStatus(StrEnum):
    """Lifecycle states for persistent client sessions."""

    ACTIVE = "ACTIVE"
    DISCONNECTED = "DISCONNECTED"
    EXPIRED = "EXPIRED"
    CLOSED = "CLOSED"


class DeliveryStatus(StrEnum):
    """At-least-once durable message delivery lifecycle."""

    CREATED = "CREATED"
    QUEUED = "QUEUED"
    DELIVERED = "DELIVERED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RETRYING = "RETRYING"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"


class MessageType(StrEnum):
    """Allowed tunnel message envelope categories."""

    MESSAGE = "message"
    COMMAND = "command"
    EVENT = "event"
    ACK = "ack"
    RESPONSE = "response"
    HEARTBEAT = "heartbeat"
    SYSTEM = "system"


class TunnelSessionDTO(BaseModel):
    """Persistent client session stored in SurrealDB (`tunnel_sessions`)."""

    model_config = ConfigDict(extra="ignore")

    session_id: str
    project_id: str
    client_id: str
    client_type: str = "agent"
    transport: str = "stdio"
    session_status: SessionStatus = SessionStatus.ACTIVE
    created_at: datetime
    last_seen: datetime
    expires_at: datetime
    last_acknowledged_sequence: int = 0
    pair_hash: str | None = None
    pair_expires_at: datetime | None = None
    conversation_title: str | None = None
    peer_session_id: str | None = None
    peer_client_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    closed_reason: str | None = None


class TunnelMessageDTO(BaseModel):
    """Durable queued message stored in SurrealDB (`tunnel_messages`)."""

    model_config = ConfigDict(extra="ignore")

    message_id: str
    session_id: str
    project_id: str
    sender_id: str
    recipient_id: str
    sequence_number: int
    message_type: MessageType = MessageType.MESSAGE
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    expires_at: datetime
    delivery_status: DeliveryStatus = DeliveryStatus.QUEUED
    retry_count: int = 0
    max_retries: int = 5
    idempotency_key: str
    correlation_id: str | None = None
    delivered_at: datetime | None = None
    acknowledged_at: datetime | None = None
    next_retry_at: datetime | None = None
    last_error: str | None = None


class TunnelAckDTO(BaseModel):
    """Idempotent recipient acknowledgement (`tunnel_acknowledgements`)."""

    model_config = ConfigDict(extra="ignore")

    ack_id: str
    message_id: str
    session_id: str
    project_id: str
    client_id: str
    sequence_number: int
    acknowledged_at: datetime


class TunnelDeliveryAttemptDTO(BaseModel):
    """Recorded delivery or retry attempt (`tunnel_delivery_attempts`)."""

    model_config = ConfigDict(extra="ignore")

    attempt_id: str
    message_id: str
    project_id: str
    session_id: str
    recipient_id: str
    attempt_number: int
    status: str
    attempted_at: datetime
    error: str | None = None


class CreateSessionInput(BaseModel):
    project_id: str = Field(min_length=1)
    client_type: str = Field(default="agent", min_length=1, max_length=64)
    transport: str = Field(default="stdio", min_length=1, max_length=32)
    ttl_seconds: int | None = Field(default=None, ge=30, le=86400)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SendMessageInput(BaseModel):
    project_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    recipient_id: str = Field(min_length=1, max_length=128)
    message_type: MessageType = MessageType.MESSAGE
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=128)
    correlation_id: str | None = Field(default=None, max_length=128)
    ttl_seconds: int | None = Field(default=None, ge=10, le=604800)


class AcknowledgeInput(BaseModel):
    message_id: str = Field(min_length=1)
    session_id: str | None = None


def payload_byte_size(payload: dict[str, Any]) -> int:
    """Compute canonical UTF-8 JSON byte length for size enforcement."""
    return len(json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8"))
