"""Persistent, thread-safe stdio JSON-RPC 2.0 MCP client for Skill Router."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from typing import Any


class SkillRouterMcpError(RuntimeError):
    """Raised when communication with the Skill Router MCP subprocess fails."""

    def __init__(self, message: str, *, code: str = "SKILL_ROUTER_UNAVAILABLE") -> None:
        super().__init__(message)
        self.code = code


class SkillRouterMcpClient:
    """Manages a single stdio JSON-RPC 2.0 session with `skill-router mcp`.

    Handles lazy startup, request timeouts, health checks, clean shutdown,
    and automatic reconnection after subprocess exit or broken pipes.
    """

    def __init__(
        self,
        *,
        binary: str,
        root_dir: str,
        surreal_db_path: str = "",
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
    ) -> None:
        self.binary = binary
        self.root_dir = root_dir
        self.surreal_db_path = surreal_db_path
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, max_retries)
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._stdout_queue: queue.Queue[str | None] = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._next_id = 1
        self._initialized = False

    def _build_cmd(self) -> list[str]:
        cmd = [self.binary, "--root", self.root_dir, "mcp"]
        if self.surreal_db_path.strip():
            cmd.extend(["--db", self.surreal_db_path.strip()])
        return cmd

    def _start_locked(self) -> None:
        self._close_locked()
        if not os.path.exists(self.binary) and os.sep in self.binary:
            raise SkillRouterMcpError(
                f"Skill Router binary not found at '{self.binary}'",
                code="SKILL_ROUTER_BINARY_MISSING",
            )
        cmd = self._build_cmd()
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise SkillRouterMcpError(
                f"Failed to start Skill Router MCP process: {exc}",
                code="SKILL_ROUTER_SPAWN_FAILED",
            ) from exc

        q: queue.Queue[str | None] = queue.Queue()

        def _read_stdout() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    q.put(line)
            finally:
                q.put(None)

        reader = threading.Thread(target=_read_stdout, name="skill-router-mcp-reader", daemon=True)
        reader.start()

        self._proc = proc
        self._stdout_queue = q
        self._reader_thread = reader
        self._initialized = False

        # Perform MCP initialize handshake
        init_resp = self._send_rpc_locked(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "circuit-mcp-gateway", "version": "1.0.0"},
            },
        )
        if "error" in init_resp:
            self._close_locked()
            raise SkillRouterMcpError(f"MCP initialize failed: {init_resp['error']}")
        # Send initialized notification (no response expected)
        self._write_line_locked(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        )
        self._initialized = True

    def _write_line_locked(self, line: str) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.poll() is not None:
            raise SkillRouterMcpError("Skill Router MCP process is not running")
        try:
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()
        except OSError as exc:
            raise SkillRouterMcpError(f"Broken pipe writing to Skill Router MCP: {exc}") from exc

    def _send_rpc_locked(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        payload = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        self._write_line_locked(payload)

        deadline = time.monotonic() + self.timeout_seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SkillRouterMcpError(
                    f"Skill Router MCP request '{method}' timed out after {self.timeout_seconds}s",
                    code="SKILL_ROUTER_TIMEOUT",
                )
            try:
                line = self._stdout_queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise SkillRouterMcpError(
                    f"Skill Router MCP request '{method}' timed out after {self.timeout_seconds}s",
                    code="SKILL_ROUTER_TIMEOUT",
                ) from exc
            if line is None:
                raise SkillRouterMcpError(
                    "Skill Router MCP process closed stdout unexpectedly",
                    code="SKILL_ROUTER_DISCONNECTED",
                )
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == req_id:
                return msg  # type: ignore[no-any-return]

    def ensure_connected(self) -> None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or not self._initialized:
                self._start_locked()

    def health_check(self) -> bool:
        with self._lock:
            try:
                if self._proc is None or self._proc.poll() is not None or not self._initialized:
                    self._start_locked()
                resp = self._send_rpc_locked("ping", {})
                return "error" not in resp
            except SkillRouterMcpError:
                return False

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Invoke a tool on the Skill Router MCP server with automatic reconnect."""
        last_err: SkillRouterMcpError | None = None
        for attempt in range(self.max_retries):
            with self._lock:
                try:
                    if self._proc is None or self._proc.poll() is not None or not self._initialized:
                        self._start_locked()
                    resp = self._send_rpc_locked(
                        "tools/call",
                        {"name": name, "arguments": arguments},
                    )
                except SkillRouterMcpError as exc:
                    last_err = exc
                    self._close_locked()
                    if attempt + 1 < self.max_retries:
                        continue
                    raise
            if "error" in resp:
                raise SkillRouterMcpError(f"MCP error calling '{name}': {resp['error']}")
            result = resp.get("result") or {}
            content_list = result.get("content") or []
            text = content_list[0].get("text", "") if content_list else ""
            if result.get("isError"):
                if "not found" in text.lower():
                    raise SkillRouterMcpError(text, code="NOT_FOUND")
                raise SkillRouterMcpError(text, code="SKILL_ROUTER_TOOL_ERROR")
            if not text:
                return {}
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"raw_text": text}
        raise last_err or SkillRouterMcpError(f"Failed calling tool '{name}'")

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._initialized = False
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def close(self) -> None:
        with self._lock:
            self._close_locked()
