"""Fail-closed transports for Cuprum: stdio `cuprum_mcp`, loopback HTTP, optional NATS."""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from adapters.cuprum.models import (
    ALLOWED_CUPRUM_TOOLS,
    bound_and_redact,
    degraded_response,
)
from ecb.config import Settings

_logger = logging.getLogger("ecb.cuprum.client")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and (parsed.hostname or "") in _LOOPBACK_HOSTS


def _load_admin_token(settings: Settings) -> str:
    if settings.cuprum_admin_token.strip():
        return settings.cuprum_admin_token.strip()
    if settings.cuprum_admin_token_file.strip():
        path = Path(settings.cuprum_admin_token_file.strip())
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return os.environ.get("CUPRUM_ADMIN_TOKEN", "").strip()


def _parse_jsonrpc_response(stdout: str, expected_id: int) -> dict[str, Any]:
    """Parse newline-delimited or Content-Length framed JSON-RPC 2.0 responses strictly."""
    raw = stdout.strip()
    if not raw:
        raise RuntimeError("Empty response from cuprum_mcp.")
    messages: list[dict[str, Any]] = []
    if raw.startswith("Content-Length:"):
        idx = 0
        while idx < len(raw):
            header_end = raw.find("\r\n\r\n", idx)
            sep_len = 4
            if header_end == -1:
                header_end = raw.find("\n\n", idx)
                sep_len = 2
            if header_end == -1:
                raise RuntimeError("Malformed Content-Length header from cuprum_mcp.")
            header = raw[idx:header_end]
            length = 0
            for line in header.splitlines():
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
            if length <= 0:
                raise RuntimeError("Missing or non-positive Content-Length from cuprum_mcp.")
            body_start = header_end + sep_len
            body_end = body_start + length
            if body_end > len(raw):
                raise RuntimeError(
                    f"Truncated Content-Length frame from cuprum_mcp: expected {length} bytes."
                )
            body = raw[body_start:body_end]
            parsed = json.loads(body)
            if not isinstance(parsed, dict):
                raise RuntimeError("Non-object JSON-RPC frame from cuprum_mcp.")
            messages.append(parsed)
            idx = body_end
    else:
        for line in raw.splitlines():
            s = line.strip()
            if s.startswith("{"):
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    messages.append(parsed)

    for msg in messages:
        if msg.get("id") == expected_id:
            return msg
    raise RuntimeError(
        f"No JSON-RPC response matching id={expected_id} received from cuprum_mcp."
    )


class CuprumMcpClient:
    """Bounded fail-closed client for `cuprum_mcp` stdio + `cuprum_controller` HTTP."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._settings = settings
        self._http_client = http_client

    def _build_stdio_argv(self) -> list[str]:
        if not self._settings.cuprum_enabled:
            raise RuntimeError("Cuprum bridge is disabled (ECB_CUPRUM_ENABLED=false).")
        if not (
            self._settings.cuprum_mcp_db_path.strip()
            and self._settings.cuprum_mcp_cluster_id.strip()
            and self._settings.cuprum_mcp_client_id.strip()
        ):
            raise RuntimeError(
                "cuprum_mcp requires ECB_CUPRUM_MCP_DB_PATH, "
                "ECB_CUPRUM_MCP_CLUSTER_ID, and ECB_CUPRUM_MCP_CLIENT_ID."
            )
        bin_name = self._settings.cuprum_mcp_bin.strip() or "cuprum_mcp"
        inner = [
            bin_name,
            "--db",
            self._settings.cuprum_mcp_db_path.strip(),
            "--cluster-id",
            self._settings.cuprum_mcp_cluster_id.strip(),
            "--client-id",
            self._settings.cuprum_mcp_client_id.strip(),
        ]
        if self._settings.cuprum_mcp_registry_path.strip():
            inner.extend(["--registry", self._settings.cuprum_mcp_registry_path.strip()])
        if self._settings.cuprum_mcp_mock_openpbs:
            inner.append("--mock-openpbs")

        distro = self._settings.cuprum_wsl_distro.strip()
        if distro:
            wsl_bin = shutil.which("wsl.exe") or "wsl.exe"
            return [wsl_bin, "-d", distro, "-e", *inner]
        resolved = shutil.which(bin_name) or bin_name
        inner[0] = resolved
        return inner

    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Invoke an allowlisted `cuprum_mcp` tool over stdio JSON-RPC (shell=False)."""
        if tool_name not in ALLOWED_CUPRUM_TOOLS:
            return degraded_response(
                "cuprum_mcp",
                f"Tool '{tool_name}' is not in the Cuprum MCP allowlist.",
            )
        try:
            argv = self._build_stdio_argv()
        except RuntimeError as exc:
            return degraded_response("cuprum_mcp", str(exc))

        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "circuit-cuprum-bridge", "version": "1.1.0"},
            },
        }
        tool_req = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        }
        wire = (
            json.dumps(init_req, separators=(",", ":"))
            + "\n"
            + json.dumps(tool_req, separators=(",", ":"))
            + "\n"
        )
        timeout = min(timeout_seconds or self._settings.cuprum_timeout_seconds, 300.0)
        try:
            proc = subprocess.run(
                argv,
                input=wire,
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
                check=False,
            )
        except FileNotFoundError:
            return degraded_response(
                "cuprum_mcp",
                f"cuprum_mcp binary '{self._settings.cuprum_mcp_bin}' not found.",
            )
        except subprocess.TimeoutExpired:
            return degraded_response(
                "cuprum_mcp",
                f"cuprum_mcp timed out after {timeout}s calling '{tool_name}'.",
            )
        except OSError as exc:
            return degraded_response("cuprum_mcp", f"Failed to launch cuprum_mcp: {exc}")

        if proc.returncode != 0:
            err_detail = (
                proc.stderr.strip()
                or proc.stdout.strip()
                or f"cuprum_mcp exited with code {proc.returncode}."
            )
            return degraded_response(
                "cuprum_mcp",
                f"cuprum_mcp exited with non-zero code {proc.returncode}: {err_detail}",
            )

        try:
            frame = _parse_jsonrpc_response(proc.stdout, expected_id=2)
        except Exception as exc:
            return degraded_response("cuprum_mcp", f"Invalid JSON-RPC from cuprum_mcp: {exc}")

        if "error" in frame:
            return {
                "available": True,
                "status": "ERROR",
                "tool": tool_name,
                "error": bound_and_redact(frame["error"], max_bytes=4096),
            }

        result = frame.get("result") or {}
        if isinstance(result, dict) and result.get("isError"):
            return {
                "available": True,
                "status": "ERROR",
                "tool": tool_name,
                "error": bound_and_redact(result, max_bytes=4096),
            }
        # Unwrap MCP content text JSON when present
        payload: Any = result
        if isinstance(result, dict) and isinstance(result.get("content"), list):
            texts = [
                str(c.get("text", ""))
                for c in result["content"]
                if isinstance(c, dict) and c.get("type") == "text"
            ]
            joined = "".join(texts).strip()
            if joined.startswith(("{", "[")):
                try:
                    payload = json.loads(joined)
                except ValueError:
                    payload = joined
            elif joined:
                payload = joined
        return {
            "available": True,
            "status": "OK",
            "tool": tool_name,
            "data": bound_and_redact(payload, max_bytes=self._settings.cuprum_max_output_bytes),
        }

    def admin_request(
        self,
        method: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Call loopback Cuprum Admin Panel `/api/admin/requests` with env/file Bearer token."""
        if not self._settings.cuprum_enabled:
            return degraded_response("cuprum_admin", "Cuprum bridge is disabled.")
        url = self._settings.cuprum_admin_url.strip()
        if not _is_loopback_url(url):
            return degraded_response(
                "cuprum_admin",
                "Refusing non-loopback cuprum_admin_url (must be 127.0.0.1/localhost).",
            )
        token = _load_admin_token(self._settings)
        headers: dict[str, str] = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            if self._http_client is not None:
                resp = self._http_client.request(
                    method, url, json=body, params=params, headers=headers
                )
            else:
                with httpx.Client(timeout=self._settings.cuprum_timeout_seconds) as client:
                    resp = client.request(method, url, json=body, params=params, headers=headers)
        except Exception as exc:
            return degraded_response(
                "cuprum_admin",
                f"Cuprum Admin Panel unreachable at {url}: {type(exc).__name__}",
            )

        if resp.status_code >= 400:
            return {
                "available": True,
                "status": "ERROR",
                "http_status": resp.status_code,
                "error": bound_and_redact(resp.text, max_bytes=2048),
            }
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text}
        return {
            "available": True,
            "status": "OK",
            "http_status": resp.status_code,
            "data": bound_and_redact(data, max_bytes=self._settings.cuprum_max_output_bytes),
        }

    def fetch_metrics(self) -> dict[str, Any]:
        """Read bounded OpenMetrics snapshot from loopback `http://127.0.0.1:9108/metrics`."""
        url = self._settings.cuprum_metrics_url.strip()
        if not _is_loopback_url(url):
            return degraded_response(
                "cuprum_metrics",
                "Refusing non-loopback cuprum_metrics_url (must be 127.0.0.1/localhost).",
            )
        try:
            if self._http_client is not None:
                resp = self._http_client.get(url)
            else:
                with httpx.Client(timeout=min(self._settings.cuprum_timeout_seconds, 10.0)) as c:
                    resp = c.get(url)
        except Exception as exc:
            return degraded_response(
                "cuprum_metrics",
                f"Cuprum metrics endpoint unreachable at {url}: {type(exc).__name__}",
            )
        if resp.status_code >= 400:
            return degraded_response("cuprum_metrics", f"HTTP {resp.status_code}")
        return {
            "available": True,
            "status": "OK",
            "data": bound_and_redact(resp.text, max_bytes=self._settings.cuprum_max_output_bytes),
        }

    def emit_event(self, subject: str, payload: dict[str, Any]) -> bool:
        """Publish a redacted JSON event to loopback NATS using the core TCP `PUB` protocol.

        Matches Cuprum's `event_bus.rs` wire framing (`PUB <subject> <len>\\r\\n<json>\\r\\n`)
        with zero hard dependency on `nats-py`. Rejects non-loopback `cuprum_nats_url` and
        unapproved subject prefixes; returns `False` when disabled or unreachable.
        """
        if not self._settings.cuprum_nats_enabled:
            return False
        if not subject.startswith(
            ("cuprum.tools.", "cuprum.jobs.", "cuprum.circuit.", "cuprum.admin.requests.")
        ):
            _logger.warning("Refusing unapproved NATS subject prefix: %s", subject)
            return False
        parsed = urlparse(self._settings.cuprum_nats_url.strip())
        host = parsed.hostname or ""
        if parsed.scheme not in ("nats", "tcp") or host not in _LOOPBACK_HOSTS:
            _logger.warning(
                "Refusing non-loopback or invalid cuprum_nats_url: %s",
                self._settings.cuprum_nats_url,
            )
            return False
        port = parsed.port or 4222
        body = json.dumps(
            {
                "subject": subject,
                "source": "circuit",
                "payload": bound_and_redact(payload, max_bytes=4096),
            },
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        frame = (
            b'CONNECT {"verbose":false,"pedantic":false}\r\n'
            + f"PUB {subject} {len(body)}\r\n".encode("ascii")
            + body
            + b"\r\nPING\r\n"
        )
        timeout = min(max(self._settings.cuprum_timeout_seconds, 0.2), 5.0)
        try:
            with socket.create_connection((host, port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                # Read initial INFO line (or tolerate immediate EOF on minimal receivers)
                _ = sock.recv(4096)
                sock.sendall(frame)
                resp = sock.recv(1024)
            return b"PONG" in resp or b"-ERR" not in resp
        except OSError as exc:
            _logger.debug("NATS publish to %s:%s failed: %s", host, port, type(exc).__name__)
            return False
