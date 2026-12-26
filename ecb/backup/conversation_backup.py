"""Conversation JSON backup to Google Drive (`CIRCUIT-Backups`) for IDE and web agents."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ecb.backup.storage import BackupStorageBackend, GDriveCliBackupStorage

CIRCUIT_BACKUPS_FOLDER = "CIRCUIT-Backups"
CONVERSATION_BACKUP_SCHEMA_VERSION = "1.0"
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def compress_chat_name(chat_name: str, max_len: int = 40) -> str:
    """Compress a chat title into a compact lowercase filename-safe slug."""
    cleaned = _NON_ALNUM_RE.sub("-", (chat_name or "").strip().lower()).strip("-")
    if not cleaned:
        return "chat"
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len].rstrip("-") or "chat"


def format_conversation_backup_filename(
    chat_name: str,
    now_utc: datetime | None = None,
    *,
    max_slug_len: int = 40,
) -> str:
    """Build `<YYYYMMDDTHHMMSSZ>_<compressed-chat-name>.json` filename."""
    ts = (now_utc or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = compress_chat_name(chat_name, max_len=max_slug_len)
    return f"{ts}_{slug}.json"


def check_gdrive_connected(timeout_seconds: int = 15) -> dict[str, Any]:
    """Check whether Google Drive is connected via the bare `gdrive` CLI.

    Never reads OAuth tokens from disk or environment and never logs credentials.
    """
    if not shutil.which("gdrive"):
        return {
            "connected": False,
            "backend": "gdrive-cli",
            "reason": "The 'gdrive' CLI is not available on PATH.",
        }
    try:
        proc = subprocess.run(
            ["gdrive", "readonly", "quota", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
    except Exception as exc:
        return {
            "connected": False,
            "backend": "gdrive-cli",
            "reason": f"Failed to probe Google Drive connectivity: {type(exc).__name__}",
        }
    if proc.returncode == 0:
        return {
            "connected": True,
            "backend": "gdrive-cli",
            "detail": (proc.stdout or "").strip()[:300],
        }
    detail = (proc.stderr or proc.stdout or "").strip()
    return {
        "connected": False,
        "backend": "gdrive-cli",
        "reason": detail[:300] if detail else f"gdrive exited with code {proc.returncode}",
    }


def build_conversation_backup_payload(
    *,
    chat_name: str,
    filename: str,
    project_id: str,
    project_name: str = "",
    session_id: str | None = None,
    peer_session_id: str | None = None,
    client_id: str | None = None,
    peer_client_id: str | None = None,
    transport: str | None = None,
    session_status: str | None = None,
    tunnel_messages: list[dict[str, Any]] | None = None,
    transcript_messages: list[dict[str, Any]] | None = None,
    folder_name: str = CIRCUIT_BACKUPS_FOLDER,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Assemble the canonical JSON payload for a CIRCUIT conversation backup.

    Excludes pairing hashes, API keys, passwords, and other secrets.
    """
    ts = (now_utc or datetime.now(UTC)).astimezone(UTC)
    combined: list[dict[str, Any]] = []

    for msg in sorted(tunnel_messages or [], key=lambda m: int(m.get("sequence_number", 0))):
        combined.append(
            {
                "origin": "tunnel",
                "message_id": msg.get("message_id"),
                "sequence_number": msg.get("sequence_number"),
                "session_id": msg.get("session_id"),
                "sender_id": msg.get("sender_id"),
                "recipient_id": msg.get("recipient_id"),
                "message_type": msg.get("message_type"),
                "delivery_status": msg.get("delivery_status"),
                "created_at": msg.get("created_at"),
                "payload": msg.get("payload", {}),
            }
        )

    for idx, entry in enumerate(transcript_messages or [], start=1):
        if isinstance(entry, dict):
            combined.append({"origin": "client_transcript", "index": idx, **entry})
        else:
            combined.append({"origin": "client_transcript", "index": idx, "content": str(entry)})

    return {
        "schema_version": CONVERSATION_BACKUP_SCHEMA_VERSION,
        "backup_kind": "circuit_conversation_backup",
        "backup_created_at": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "folder_name": folder_name,
        "filename": filename,
        "chat_name": chat_name or "Untitled chat",
        "chat_name_compressed": compress_chat_name(chat_name),
        "project_id": project_id,
        "project_name": project_name,
        "session_id": session_id,
        "peer_session_id": peer_session_id,
        "client_id": client_id,
        "peer_client_id": peer_client_id,
        "transport": transport,
        "session_status": session_status,
        "message_count": len(combined),
        "messages": combined,
    }


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def prepare_conversation_backup(
    *,
    payload: dict[str, Any],
    folder_name: str = CIRCUIT_BACKUPS_FOLDER,
    stage_local: bool = False,
    stage_dir: Path | None = None,
) -> dict[str, Any]:
    """Prepare a sanitized conversation backup JSON for the calling agent to upload to Drive.

    Designed so Antigravity (bare `gdrive` CLI) or web agents (ChatGPT/Claude Google Drive
    connector) perform the connectivity check, folder creation, and upload directly —
    no secondary OAuth login or subprocess Drive credentials required inside the Python server.
    """
    filename = str(
        payload.get("filename")
        or format_conversation_backup_filename(str(payload.get("chat_name") or "chat"))
    )
    raw_bytes = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
    digest = _sha256_bytes(raw_bytes)
    msg_count = int(payload.get("message_count", 0))

    result: dict[str, Any] = {
        "ok": True,
        "status": "ready_for_drive_upload",
        "folder_name": folder_name,
        "filename": filename,
        "size_bytes": len(raw_bytes),
        "sha256": digest,
        "message_count": msg_count,
        "payload": payload,
        "instructions": (
            "1. Check that Google Drive is connected in your client "
            "(Antigravity: `gdrive readonly quota --json`; Web: your Google Drive connector). "
            "If not connected, stop and ask the user to connect Google Drive. "
            f"2. Ensure folder '{folder_name}' exists in Google Drive (create it if missing). "
            f"3. Upload this JSON as '{filename}' inside '{folder_name}'."
        ),
    }
    if stage_local:
        target_dir = stage_dir or (Path(".ecb") / "conversation_backups")
        target_dir.mkdir(parents=True, exist_ok=True)
        staged_path = target_dir / filename
        if staged_path.exists():
            raise FileExistsError(
                f"Refusing to overwrite existing staged backup '{filename}'."
            )
        staged_path.write_bytes(raw_bytes)
        result["staged_path"] = str(staged_path.resolve())
        result["instructions"] = (
            "1. Check that Google Drive is connected in your client "
            "(Antigravity: `gdrive readonly quota --json`; Web: your Google Drive connector). "
            "If not connected, stop and ask the user to connect Google Drive. "
            f"2. Ensure folder '{folder_name}' exists in Google Drive (create it if missing). "
            f"3. Upload '{staged_path.resolve()}' as '{filename}' inside '{folder_name}'."
        )
    return result


def backup_conversation_to_gdrive(
    *,
    payload: dict[str, Any],
    folder_name: str = CIRCUIT_BACKUPS_FOLDER,
    storage: BackupStorageBackend | None = None,
    drive_checker: Callable[[], dict[str, Any]] = check_gdrive_connected,
    stage_only: bool = False,
    stage_dir: Path | None = None,
    return_payload_if_unconnected: bool = True,
) -> dict[str, Any]:
    """Check Google Drive connectivity, ensure `CIRCUIT-Backups`, and upload JSON backup.

    Never overwrites an existing file and never fakes success when Drive is disconnected.
    """
    filename = str(payload.get("filename") or format_conversation_backup_filename(
        str(payload.get("chat_name") or "chat")
    ))
    raw_bytes = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
    digest = _sha256_bytes(raw_bytes)
    msg_count = int(payload.get("message_count", 0))

    if stage_only:
        target_dir = stage_dir or (Path(".ecb") / "conversation_backups")
        target_dir.mkdir(parents=True, exist_ok=True)
        staged_path = target_dir / filename
        if staged_path.exists():
            raise FileExistsError(
                f"Refusing to overwrite existing staged backup '{filename}'."
            )
        staged_path.write_bytes(raw_bytes)
        return {
            "ok": True,
            "status": "staged_for_upload",
            "folder_name": folder_name,
            "filename": filename,
            "staged_path": str(staged_path.resolve()),
            "size_bytes": len(raw_bytes),
            "sha256": digest,
            "message_count": msg_count,
            "instructions": (
                f"Verify Google Drive is connected, ensure folder '{folder_name}' exists "
                f"(create it if missing), then upload '{staged_path.resolve()}' as '{filename}'."
            ),
        }

    # Check Google Drive connectivity BEFORE creating any folder or attempting upload.
    drive_status = drive_checker()
    if not drive_status.get("connected"):
        out: dict[str, Any] = {
            "ok": False,
            "status": "drive_not_connected",
            "connected": False,
            "reason": drive_status.get("reason", "Google Drive is not connected."),
            "folder_name": folder_name,
            "filename": filename,
            "size_bytes": len(raw_bytes),
            "sha256": digest,
            "message_count": msg_count,
            "instructions": (
                "Google Drive is not connected on the CIRCUIT backend. "
                "If you are a web agent (ChatGPT/Claude) with your own Google Drive connector: "
                f"first confirm it is connected, create folder '{folder_name}' if missing, "
                f"and save `payload` as '{filename}'. "
                "If you are in Antigravity IDE: verify `gdrive readonly quota --json` succeeds, "
                f"create folder '{folder_name}' if missing, and upload the JSON via "
                "`gdrive mutate upload`."
            ),
        }
        if return_payload_if_unconnected:
            out["payload"] = payload
        return out

    backend = storage or GDriveCliBackupStorage(folder_name=folder_name)
    folder_id = backend.ensure_folder()

    with tempfile.TemporaryDirectory(prefix="circuit_chat_bkp_") as tmp_dir:
        local_file = Path(tmp_dir) / filename
        local_file.write_bytes(raw_bytes)
        uploaded = backend.upload_file(local_file, filename)

    return {
        "ok": True,
        "status": "uploaded",
        "connected": True,
        "folder_name": folder_name,
        "folder_id": folder_id,
        "filename": filename,
        "remote_id": uploaded.remote_id,
        "size_bytes": uploaded.size_bytes if uploaded.size_bytes is not None else len(raw_bytes),
        "sha256": digest,
        "message_count": msg_count,
    }
