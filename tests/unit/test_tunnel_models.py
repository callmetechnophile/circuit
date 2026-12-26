"""Unit tests for Continuous Bidirectional Tunnel V0.1 models and limits."""

from __future__ import annotations

from ecb.tunnel.models import (
    CreateSessionInput,
    DeliveryStatus,
    MessageType,
    SendMessageInput,
    SessionStatus,
    payload_byte_size,
)


def test_tunnel_enums_and_payload_size() -> None:
    assert SessionStatus.ACTIVE.value == "ACTIVE"
    assert DeliveryStatus.ACKNOWLEDGED.value == "ACKNOWLEDGED"
    assert DeliveryStatus.RETRYING.value == "RETRYING"
    assert DeliveryStatus.FAILED.value == "FAILED"
    assert MessageType.COMMAND.value == "command"
    assert payload_byte_size({"msg": "hello"}) == len('{"msg":"hello"}')


def test_tunnel_input_validation_defaults() -> None:
    s = CreateSessionInput(project_id="p1")
    assert s.client_type == "agent"
    assert s.transport == "stdio"
    m = SendMessageInput(project_id="p1", session_id="s1", recipient_id="agent-b")
    assert m.message_type == MessageType.MESSAGE
    assert m.payload == {}
