"""Unit tests for CIRCUIT conversation backup (`CIRCUIT-Backups`) helper."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ecb.backup.conversation_backup import (
    CIRCUIT_BACKUPS_FOLDER,
    backup_conversation_to_gdrive,
    build_conversation_backup_payload,
    compress_chat_name,
    format_conversation_backup_filename,
    prepare_conversation_backup,
)
from ecb.backup.storage import LocalDirectoryBackupStorage, StoredBackupObject


class _RecordingStorage:
    """Test double asserting `ensure_folder` runs strictly before `upload_file`."""

    backend_name = "recording-fake"

    def __init__(self, folder_id: str = "folder-circuit-123") -> None:
        self.folder_id = folder_id
        self.calls: list[str] = []
        self.uploaded: dict[str, bytes] = {}

    def ensure_folder(self) -> str:
        self.calls.append("ensure_folder")
        return self.folder_id

    def list_objects(self) -> list[StoredBackupObject]:
        return [
            StoredBackupObject(name=n, remote_id=f"id-{n}", size_bytes=len(b))
            for n, b in self.uploaded.items()
        ]

    def upload_file(self, local_path: Path, remote_name: str) -> StoredBackupObject:
        self.calls.append(f"upload_file:{remote_name}")
        data = local_path.read_bytes()
        if remote_name in self.uploaded:
            raise FileExistsError(f"Duplicate upload: {remote_name}")
        self.uploaded[remote_name] = data
        return StoredBackupObject(
            name=remote_name,
            remote_id=f"id-{remote_name}",
            size_bytes=len(data),
        )

    def download_file(self, remote_id_or_name: str, local_path: Path) -> Path:
        raise NotImplementedError

    def delete_object(self, remote_id_or_name: str) -> None:
        raise NotImplementedError


def test_compress_chat_name_slugifies_and_truncates() -> None:
    assert compress_chat_name("Continuous Tunnel Test — v0.1!!") == "continuous-tunnel-test-v0-1"
    assert compress_chat_name("   ") == "chat"
    long_title = "A" * 20 + " " + "B" * 35
    slug = compress_chat_name(long_title, max_len=30)
    assert len(slug) <= 30
    assert not slug.endswith("-")


def test_format_conversation_backup_filename_utc() -> None:
    ts = datetime(2026, 12, 26, 14, 35, 12, tzinfo=UTC)
    name = format_conversation_backup_filename("My CIRCUIT Chat: Live Pairing!", now_utc=ts)
    assert name == "20261226T143512Z_my-circuit-chat-live-pairing.json"


def test_build_payload_orders_tunnel_messages_and_excludes_secrets() -> None:
    ts = datetime(2026, 12, 26, 14, 40, 0, tzinfo=UTC)
    filename = format_conversation_backup_filename("Pairing Check", now_utc=ts)
    payload = build_conversation_backup_payload(
        chat_name="Pairing Check",
        filename=filename,
        project_id="proj-1",
        project_name="CIRCUIT",
        session_id="sess-1",
        peer_session_id="sess-2",
        client_id="antigravity-local",
        peer_client_id="chatgpt-web",
        transport="stdio",
        session_status="ACTIVE",
        tunnel_messages=[
            {
                "message_id": "m2",
                "sequence_number": 2,
                "session_id": "sess-2",
                "sender_id": "chatgpt-web",
                "recipient_id": "antigravity-local",
                "message_type": "message",
                "delivery_status": "ACKNOWLEDGED",
                "created_at": "2026-12-26T14:30:02Z",
                "payload": {"text": "second"},
            },
            {
                "message_id": "m1",
                "sequence_number": 1,
                "session_id": "sess-1",
                "sender_id": "antigravity-local",
                "recipient_id": "chatgpt-web",
                "message_type": "system",
                "delivery_status": "ACKNOWLEDGED",
                "created_at": "2026-12-26T14:30:01Z",
                "payload": {"event": "peer_joined"},
            },
        ],
        transcript_messages=[{"role": "user", "content": "CIRCUIT backup"}],
        now_utc=ts,
    )
    assert payload["folder_name"] == CIRCUIT_BACKUPS_FOLDER
    assert payload["message_count"] == 3
    assert [m.get("sequence_number") for m in payload["messages"][:2]] == [1, 2]
    assert payload["messages"][2]["origin"] == "client_transcript"
    dumped = json.dumps(payload)
    assert "pair_hash" not in dumped


def test_backup_refuses_when_gdrive_not_connected() -> None:
    storage = _RecordingStorage()
    payload = build_conversation_backup_payload(
        chat_name="Offline Check",
        filename="20261226T144000Z_offline-check.json",
        project_id="proj-1",
    )
    res = backup_conversation_to_gdrive(
        payload=payload,
        storage=storage,
        drive_checker=lambda: {"connected": False, "reason": "not signed in"},
    )
    assert res["ok"] is False
    assert res["status"] == "drive_not_connected"
    assert storage.calls == []  # Never creates folder or uploads when disconnected
    assert res["payload"]["filename"] == "20261226T144000Z_offline-check.json"


def test_backup_creates_folder_before_uploading() -> None:
    storage = _RecordingStorage(folder_id="fld-abc")
    payload = build_conversation_backup_payload(
        chat_name="Live Test",
        filename="20261226T144100Z_live-test.json",
        project_id="proj-1",
    )
    res = backup_conversation_to_gdrive(
        payload=payload,
        storage=storage,
        drive_checker=lambda: {"connected": True, "backend": "gdrive-cli"},
    )
    assert res["ok"] is True
    assert res["status"] == "uploaded"
    assert res["folder_name"] == "CIRCUIT-Backups"
    assert res["folder_id"] == "fld-abc"
    assert storage.calls == ["ensure_folder", "upload_file:20261226T144100Z_live-test.json"]
    parsed = json.loads(storage.uploaded["20261226T144100Z_live-test.json"].decode("utf-8"))
    assert parsed["chat_name"] == "Live Test"


def test_stage_only_refuses_overwrite(tmp_path: Path) -> None:
    payload = build_conversation_backup_payload(
        chat_name="Stage Check",
        filename="20261226T144200Z_stage-check.json",
        project_id="proj-1",
    )
    first = backup_conversation_to_gdrive(payload=payload, stage_only=True, stage_dir=tmp_path)
    assert first["ok"] is True
    assert first["status"] == "staged_for_upload"
    assert Path(first["staged_path"]).is_file()
    with pytest.raises(FileExistsError):
        backup_conversation_to_gdrive(payload=payload, stage_only=True, stage_dir=tmp_path)


def test_prepare_conversation_backup_for_client_upload(tmp_path: Path) -> None:
    payload = build_conversation_backup_payload(
        chat_name="Client Upload",
        filename="20261226T144400Z_client-upload.json",
        project_id="proj-1",
        tunnel_messages=[
            {
                "message_id": "m1",
                "sequence_number": 1,
                "session_id": "sess-1",
                "sender_id": "chatgpt-web",
                "recipient_id": "antigravity-local",
                "message_type": "system",
                "delivery_status": "ACKNOWLEDGED",
                "created_at": "2026-12-26T14:44:00Z",
                "payload": {"event": "peer_joined"},
            }
        ],
    )
    direct = prepare_conversation_backup(payload=payload)
    assert direct["ok"] is True
    assert direct["status"] == "ready_for_drive_upload"
    assert direct["folder_name"] == CIRCUIT_BACKUPS_FOLDER
    assert direct["filename"] == "20261226T144400Z_client-upload.json"
    assert direct["message_count"] == 1
    assert direct["payload"]["messages"][0]["origin"] == "tunnel"
    assert "staged_path" not in direct

    staged = prepare_conversation_backup(payload=payload, stage_local=True, stage_dir=tmp_path)
    assert staged["ok"] is True
    assert Path(staged["staged_path"]).is_file()
    with pytest.raises(FileExistsError):
        prepare_conversation_backup(payload=payload, stage_local=True, stage_dir=tmp_path)


def test_backup_with_local_directory_storage_roundtrip(tmp_path: Path) -> None:
    storage = LocalDirectoryBackupStorage(tmp_path / CIRCUIT_BACKUPS_FOLDER)
    payload = build_conversation_backup_payload(
        chat_name="Local Storage",
        filename="20261226T144300Z_local-storage.json",
        project_id="proj-1",
    )
    res = backup_conversation_to_gdrive(
        payload=payload,
        storage=storage,
        drive_checker=lambda: {"connected": True},
    )
    assert res["ok"] is True
    assert (tmp_path / CIRCUIT_BACKUPS_FOLDER / "20261226T144300Z_local-storage.json").is_file()
