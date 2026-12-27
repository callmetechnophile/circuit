"""General all-project autonomous multi-account orchestrator for CIRCUIT.

Preflights currently connected accounts + live SurrealDB & Redis health, gates execution on
explicit user per-account job assignments (`work` or `idle`), and advances assigned jobs
through an autonomous lease-protected loop across all connected accounts.
"""

from __future__ import annotations

import threading
from typing import Any

from adapters.surrealdb.client import SurrealDatabase
from ecb.awareness.context_window import SharedContextWindowService, _iso
from ecb.awareness.models import redact_secrets
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.awareness.service import AwarenessService
from ecb.awareness.web_chats import WebChatService, _validate_chat_id
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, NotFoundError, ValidationDomainError
from ecb.domain.models import utc_now
from ecb.security.context import CallerContext
from ecb.tunnel.models import SessionStatus
from ecb.tunnel.service import TunnelService

_ALLOWED_MODES = frozenset({"work", "idle"})
_ALLOWED_EXEC_MODES = frozenset({"sequential", "parallel"})
_ALLOWED_COMPLETE_STATUS = frozenset({"DONE", "FAILED"})


class OrchestratorService:
    """Domain-agnostic preflight -> assign -> autonomous loop coordinator."""

    def __init__(
        self,
        settings: Settings,
        surreal_db: SurrealDatabase,
        web_chats: WebChatService,
        shared_context: SharedContextWindowService,
        awareness: AwarenessService,
        tunnel: TunnelService,
        redis_coord: RedisCoordinator | None = None,
    ) -> None:
        self._settings = settings
        self._db = surreal_db
        self._web_chats = web_chats
        self._shared_context = shared_context
        self._awareness = awareness
        self._tunnel = tunnel
        self._redis = redis_coord or shared_context._redis
        self._lock = threading.RLock()

    @staticmethod
    def _require_access(caller: CallerContext, project_id: str) -> None:
        if not caller.can_access_project(project_id):
            raise AuthorizationError(
                f"Client '{caller.client_id}' is not authorized for project '{project_id}'."
            )

    @staticmethod
    def _require_writer(caller: CallerContext, project_id: str) -> None:
        OrchestratorService._require_access(caller, project_id)
        if caller.is_admin:
            return
        if not caller.roles or caller.roles == frozenset({Role.READER}):
            raise AuthorizationError("Read-only clients cannot mutate orchestrator state.")

    @staticmethod
    def _lease_key(chat_id: str, account_id: str) -> str:
        return f"circuit:orch:{chat_id}:lease:{account_id}"

    def _acquire_lease(self, chat_id: str, account_id: str, ttl_seconds: int = 300) -> bool:
        client = self._redis._get_client()
        if client is None:
            return True  # DB status transition guarded by self._lock serves as fallback
        try:
            ok = client.set(self._lease_key(chat_id, account_id), "1", nx=True, ex=ttl_seconds)
            return bool(ok)
        except Exception:
            return True

    def _release_lease(self, chat_id: str, account_id: str) -> None:
        client = self._redis._get_client()
        if client is None:
            return
        try:
            client.delete(self._lease_key(chat_id, account_id))
        except Exception:
            return

    def _surreal_health(self) -> dict[str, Any]:
        try:
            ok = bool(self._db.health_check())
        except Exception:
            ok = False
        return {"connected": ok, "binding": "127.0.0.1:8010"}

    def _discover_accounts(
        self,
        caller: CallerContext,
        project_id: str,
        chat: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Merge connected accounts from tunnel_sessions, agent_identities, and web_chats."""
        found: dict[str, dict[str, Any]] = {}

        # 1. Active tunnel sessions
        try:
            sessions = self._tunnel.list_sessions(
                caller, project_id, status=SessionStatus.ACTIVE
            )
            for s in sessions:
                aid = s.client_id
                found[aid] = {
                    "account_id": aid,
                    "provider": s.client_type,
                    "transport": s.transport,
                    "source": "tunnel_session",
                    "status": s.session_status.value,
                    "last_seen": _iso(s.last_seen),
                }
        except Exception:
            pass

        # 2. Live registered awareness agents
        try:
            agents = self._awareness.list_agents(caller, project_id)
            for a in agents:
                raw_agent = a.get("agent")
                ident: dict[str, Any] = raw_agent if isinstance(raw_agent, dict) else a
                aid = str(ident.get("agent_id") or "")
                if not aid:
                    continue
                if aid not in found:
                    found[aid] = {
                        "account_id": aid,
                        "provider": str(ident.get("provider") or "unknown"),
                        "transport": str(ident.get("transport") or "unknown"),
                        "source": "awareness_agent",
                        "status": str(a.get("presence_status") or "ACTIVE"),
                        "last_seen": (
                            (a.get("presence") or {}).get("last_seen")
                            or ident.get("updated_at")
                            or ident.get("created_at")
                        ),
                    }
        except Exception:
            pass

        # 3. Chat connected_agents
        if chat:
            for item in chat.get("connected_agents", []):
                aid = str(item.get("agent_id") or "")
                if aid and aid not in found:
                    found[aid] = {
                        "account_id": aid,
                        "provider": str(item.get("provider") or "web"),
                        "transport": "mcp",
                        "source": "web_chat",
                        "status": "CONNECTED",
                        "last_seen": item.get("last_seen"),
                    }

        # Always include the caller itself if not already listed
        if caller.client_id not in found:
            found[caller.client_id] = {
                "account_id": caller.client_id,
                "provider": caller.origin,
                "transport": caller.origin,
                "source": "current_caller",
                "status": "ACTIVE",
                "last_seen": _iso(utc_now()),
            }
        return sorted(found.values(), key=lambda x: str(x["account_id"]))

    @staticmethod
    def _build_ask_user_prompt(
        accounts: list[dict[str, Any]],
        surreal_ok: bool,
        redis_health: dict[str, Any],
        chat_id: str,
    ) -> str:
        lines = [
            f"CIRCUIT Preflight Complete (chat_id: {chat_id})",
            f"- SurrealDB (127.0.0.1:8010): {'CONNECTED' if surreal_ok else 'UNREACHABLE'}",
            f"- Redis (127.0.0.1:6379): {redis_health.get('mode', 'unknown').upper()}",
            f"- Connected accounts found: {len(accounts)}",
            "",
            "Assign each connected account a job (`work`) or keep it parked (`idle`):",
        ]
        for idx, acc in enumerate(accounts, start=1):
            lines.append(
                f"  {idx}. {acc['account_id']} ({acc['provider']}, {acc['status']}) "
                "-> [work: <describe job> | idle]"
            )
        lines.append("")
        lines.append(
            "Reply with each account's assignment (and sequential or parallel mode). "
            "No work will begin until you confirm via `orchestrator_assign`."
        )
        return "\n".join(lines)

    def start(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        repo: str | None = None,
        branch: str | None = None,
        chat_id: str | None = None,
        title: str = "CIRCUIT orchestrated session",
        new_chat: bool = False,
        include_github: bool = True,
        max_iterations: int = 10,
    ) -> dict[str, Any]:
        """Run preflight (accounts + SurrealDB + Redis + optional GitHub) & wait for assignments."""
        self._require_writer(caller, project_id)
        if max_iterations < 1 or max_iterations > 100:
            raise ValidationDomainError("max_iterations must be between 1 and 100.")

        surreal_status = self._surreal_health()
        redis_health = self._redis.health()

        # Connect/reuse persistent chat_id (optionally refreshing GitHub)
        cw = self._web_chats.connect_web(
            caller,
            project_id=project_id,
            repo=repo if include_github else None,
            branch=branch if include_github else None,
            title=title,
            chat_id=chat_id,
            new_chat=new_chat,
            provider=caller.origin,
        )
        cid = str(cw["chat_id"])
        chat = self._web_chats._load_chat_db(cid)
        accounts = self._discover_accounts(caller, project_id, chat)

        now_iso = _iso(utc_now())
        orch_state: dict[str, Any] = {
            "status": "AWAITING_ASSIGNMENTS",
            "execution_mode": "sequential",
            "max_iterations": max_iterations,
            "iterations": 0,
            "connected_accounts": accounts,
            "assignments": {},
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        self._web_chats.merge_pinned(
            caller,
            chat_id=cid,
            pinned_updates={
                "workflow_stage": "AWAITING_ASSIGNMENTS",
                "orchestrator": orch_state,
            },
        )
        ask_prompt = self._build_ask_user_prompt(
            accounts, bool(surreal_status["connected"]), redis_health, cid
        )
        return {
            "chat_id": cid,
            "project_id": project_id,
            "status": "AWAITING_ASSIGNMENTS",
            "connected_count": len(accounts),
            "connected_accounts": accounts,
            "databases": {
                "surrealdb": surreal_status,
                "redis": redis_health,
                "context_source": cw["databases"]["context_source"],
            },
            "github_freshness": cw["github_freshness"] if include_github else None,
            "max_iterations": max_iterations,
            "ask_user_prompt": ask_prompt,
            "next_tool": "orchestrator_assign",
        }

    def assign(
        self,
        caller: CallerContext,
        *,
        chat_id: str,
        assignments: dict[str, dict[str, Any]],
        execution_mode: str = "sequential",
    ) -> dict[str, Any]:
        """Store user per-account `work`/`idle` assignments and unlock the autonomous loop."""
        cid = _validate_chat_id(chat_id)
        mode_norm = execution_mode.strip().lower()
        if mode_norm not in _ALLOWED_EXEC_MODES:
            raise ValidationDomainError(
                f"Invalid execution_mode '{execution_mode}' (expected 'sequential' or 'parallel')."
            )
        if not assignments:
            raise ValidationDomainError("assignments must include at least one account.")

        with self._lock:
            chat = self._web_chats._load_chat_db(cid)
            if chat is None or chat.get("status") != "ACTIVE":
                raise NotFoundError(f"Chat '{cid}' not found or deleted.")
            project_id = str(chat["project_id"])
            self._require_writer(caller, project_id)

            prev_orch = dict((chat.get("pinned") or {}).get("orchestrator") or {})
            normalized: dict[str, dict[str, Any]] = {}
            work_order: list[str] = []

            for raw_aid, spec in assignments.items():
                aid = str(raw_aid).strip()
                if not aid:
                    raise ValidationDomainError("Account ID in assignments cannot be empty.")
                raw_mode = str(spec.get("mode", "")).strip().lower()
                if raw_mode not in _ALLOWED_MODES:
                    raise ValidationDomainError(
                        f"Account '{aid}' has invalid mode '{raw_mode}' "
                        "(expected 'work' or 'idle')."
                    )
                if raw_mode == "work":
                    job_text = str(redact_secrets(str(spec.get("job") or ""))).strip()
                    if not job_text:
                        raise ValidationDomainError(
                            f"Account '{aid}' with mode='work' requires a non-empty 'job'."
                        )
                    raw_deps = spec.get("depends_on")
                    deps = (
                        [str(d).strip() for d in raw_deps if str(d).strip()]
                        if isinstance(raw_deps, list)
                        else None
                    )
                    normalized[aid] = {
                        "mode": "work",
                        "job": job_text,
                        "depends_on": deps,
                        "job_status": "PENDING",
                        "stage_order": len(work_order) + 1,
                        "result_turn_seq": None,
                        "error": None,
                    }
                    work_order.append(aid)
                else:
                    normalized[aid] = {
                        "mode": "idle",
                        "job": None,
                        "depends_on": [],
                        "job_status": "IDLE",
                        "stage_order": None,
                        "result_turn_seq": None,
                        "error": None,
                    }

            # Fill implicit sequential dependencies if caller did not specify `depends_on`
            for idx, aid in enumerate(work_order):
                entry = normalized[aid]
                if entry["depends_on"] is None:
                    entry["depends_on"] = (
                        [work_order[idx - 1]]
                        if (mode_norm == "sequential" and idx > 0)
                        else []
                    )
                entry["job_status"] = "READY" if not entry["depends_on"] else "WAITING_ON_DEPS"

            now_iso = _iso(utc_now())
            overall_status = "RUNNING" if work_order else "COMPLETE"
            orch_state = {
                "status": overall_status,
                "execution_mode": mode_norm,
                "max_iterations": int(prev_orch.get("max_iterations", 10)),
                "iterations": 0,
                "connected_accounts": prev_orch.get("connected_accounts", []),
                "assignments": normalized,
                "created_at": prev_orch.get("created_at") or now_iso,
                "updated_at": now_iso,
            }
            self._web_chats.merge_pinned(
                caller,
                chat_id=cid,
                pinned_updates={
                    "workflow_stage": f"ORCHESTRATOR_{overall_status}",
                    "orchestrator": orch_state,
                },
            )
            self._shared_context.append_turn(
                caller,
                project_id=project_id,
                agent_id=caller.client_id,
                provider=caller.origin,
                role="system",
                content=(
                    f"Orchestrator assignments locked ({mode_norm}): "
                    + ", ".join(
                        f"{aid}={'IDLE' if v['mode']=='idle' else v['job_status']}"
                        for aid, v in normalized.items()
                    )
                ),
                chat_id=cid,
            )

        ready = [k for k, v in normalized.items() if v["job_status"] == "READY"]
        waiting = [k for k, v in normalized.items() if v["job_status"] == "WAITING_ON_DEPS"]
        idle = [k for k, v in normalized.items() if v["job_status"] == "IDLE"]
        return {
            "chat_id": cid,
            "project_id": project_id,
            "status": overall_status,
            "execution_mode": mode_norm,
            "ready_accounts": ready,
            "waiting_accounts": waiting,
            "idle_accounts": idle,
            "assignments": normalized,
            "handoff_prompt": cid,
        }

    def tick(
        self,
        caller: CallerContext,
        *,
        chat_id: str,
        agent_id: str | None = None,
        provider: str = "web",
        claim: bool = True,
    ) -> dict[str, Any]:
        """Return next autonomous action for calling account (optionally claiming lease)."""
        cid = _validate_chat_id(chat_id)
        effective_agent = (agent_id or caller.client_id).strip()[:128]
        with self._lock:
            chat = self._web_chats._load_chat_db(cid)
            if chat is None or chat.get("status") != "ACTIVE":
                raise NotFoundError(f"Chat '{cid}' not found or deleted.")
            project_id = str(chat["project_id"])
            self._require_access(caller, project_id)
            orch = dict((chat.get("pinned") or {}).get("orchestrator") or {})
            if not orch:
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "ASK_USER",
                    "reason": "Orchestrator not initialized; call orchestrator_start first.",
                }

            status = str(orch.get("status") or "AWAITING_ASSIGNMENTS")
            if status == "AWAITING_ASSIGNMENTS":
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "ASK_USER",
                    "status": status,
                    "connected_accounts": orch.get("connected_accounts", []),
                    "reason": "Waiting for user to assign each account a job or idle.",
                }
            if status == "COMPLETE":
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "COMPLETE",
                    "status": status,
                    "assignments": orch.get("assignments", {}),
                }
            if status == "HALTED_FAILED":
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "HALTED_FAILED",
                    "status": status,
                    "assignments": orch.get("assignments", {}),
                }
            if int(orch.get("iterations", 0)) >= int(orch.get("max_iterations", 10)):
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "MAX_ITERATIONS",
                    "status": status,
                    "iterations": orch.get("iterations", 0),
                    "max_iterations": orch.get("max_iterations", 10),
                }

            assignments = dict(orch.get("assignments") or {})
            mine = assignments.get(effective_agent)
            if mine is None:
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "STAY_IDLE",
                    "reason": f"Account '{effective_agent}' has no assigned job.",
                }

            js = str(mine.get("job_status") or "IDLE")
            if mine.get("mode") == "idle" or js == "IDLE":
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "STAY_IDLE",
                    "job_status": "IDLE",
                }
            if js == "DONE":
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "STAY_IDLE",
                    "job_status": "DONE",
                    "result_turn_seq": mine.get("result_turn_seq"),
                }
            if js == "FAILED":
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "HALTED_FAILED",
                    "job_status": "FAILED",
                    "error": mine.get("error"),
                }
            if js == "WAITING_ON_DEPS":
                pending_deps = [
                    d
                    for d in (mine.get("depends_on") or [])
                    if (assignments.get(d) or {}).get("job_status") != "DONE"
                ]
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "WAIT",
                    "job_status": "WAITING_ON_DEPS",
                    "waiting_for": pending_deps,
                }
            if js == "IN_PROGRESS":
                return {
                    "chat_id": cid,
                    "project_id": project_id,
                    "agent_id": effective_agent,
                    "action": "ALREADY_IN_PROGRESS",
                    "job_status": "IN_PROGRESS",
                    "job": mine.get("job"),
                }

            # js == "READY"
            is_writer = caller.is_admin or (
                bool(caller.roles) and caller.roles != frozenset({Role.READER})
            )
            if claim and not is_writer:
                raise AuthorizationError("Read-only clients cannot claim orchestrator jobs.")

            if claim:
                if not self._acquire_lease(cid, effective_agent):
                    return {
                        "chat_id": cid,
                        "project_id": project_id,
                        "agent_id": effective_agent,
                        "action": "ALREADY_IN_PROGRESS",
                        "job_status": "IN_PROGRESS",
                    }
                mine["job_status"] = "IN_PROGRESS"
                mine["provider"] = provider
                mine["started_at"] = _iso(utc_now())
                assignments[effective_agent] = mine
                orch["assignments"] = assignments
                orch["iterations"] = int(orch.get("iterations", 0)) + 1
                orch["updated_at"] = _iso(utc_now())
                self._web_chats.merge_pinned(
                    caller, chat_id=cid, pinned_updates={"orchestrator": orch}
                )

            turns = self._web_chats._load_chat_turns_db(project_id, cid)
            return {
                "chat_id": cid,
                "project_id": project_id,
                "agent_id": effective_agent,
                "action": "EXECUTE_JOB",
                "job_status": "IN_PROGRESS" if claim else "READY",
                "job": mine.get("job"),
                "stage_order": mine.get("stage_order"),
                "upstream_outputs": [
                    {
                        "turn_seq": t.get("turn_seq"),
                        "agent_id": t.get("agent_id"),
                        "role": t.get("role"),
                        "content": t.get("content"),
                    }
                    for t in turns[-10:]
                ],
                "complete_instruction": (
                    f"When finished, call orchestrator_complete(chat_id='{cid}', "
                    f"agent_id='{effective_agent}', content='<results>', status='DONE')."
                ),
            }

    def complete(
        self,
        caller: CallerContext,
        *,
        chat_id: str,
        agent_id: str,
        content: str,
        status: str = "DONE",
        error: str | None = None,
        provider: str = "web",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Record completed/failed job output, unlock downstream dependents, update loop state."""
        cid = _validate_chat_id(chat_id)
        norm_status = status.strip().upper()
        if norm_status not in _ALLOWED_COMPLETE_STATUS:
            raise ValidationDomainError("status must be 'DONE' or 'FAILED'.")
        effective_agent = agent_id.strip()[:128]

        with self._lock:
            chat = self._web_chats._load_chat_db(cid)
            if chat is None or chat.get("status") != "ACTIVE":
                raise NotFoundError(f"Chat '{cid}' not found or deleted.")
            project_id = str(chat["project_id"])
            self._require_writer(caller, project_id)

            orch = dict((chat.get("pinned") or {}).get("orchestrator") or {})
            assignments = dict(orch.get("assignments") or {})
            if effective_agent not in assignments:
                raise NotFoundError(
                    f"Account '{effective_agent}' has no assignment in chat '{cid}'."
                )

            safe_content = str(redact_secrets(content))
            safe_error = str(redact_secrets(error))[:400] if error else None
            turn_res = self._shared_context.append_turn(
                caller,
                project_id=project_id,
                agent_id=effective_agent,
                provider=provider,
                role="assistant",
                content=safe_content,
                chat_id=cid,
                idempotency_key=idempotency_key,
            )
            turn_seq = int(turn_res["turn"]["turn_seq"])

            entry = dict(assignments[effective_agent])
            entry["job_status"] = norm_status
            entry["result_turn_seq"] = turn_seq
            entry["error"] = safe_error
            entry["completed_at"] = _iso(utc_now())
            assignments[effective_agent] = entry
            self._release_lease(cid, effective_agent)

            # Unlock downstream jobs whose dependencies are ALL DONE
            unlocked: list[str] = []
            if norm_status == "DONE":
                for other_id, other in assignments.items():
                    if other.get("mode") != "work":
                        continue
                    if other.get("job_status") == "WAITING_ON_DEPS":
                        deps = other.get("depends_on") or []
                        if all(
                            (assignments.get(d) or {}).get("job_status") == "DONE"
                            for d in deps
                        ):
                            other["job_status"] = "READY"
                            unlocked.append(other_id)

            work_items = [v for v in assignments.values() if v.get("mode") == "work"]
            if norm_status == "FAILED":
                overall = "HALTED_FAILED"
            elif work_items and all(v.get("job_status") == "DONE" for v in work_items):
                overall = "COMPLETE"
            else:
                overall = "RUNNING"

            orch["assignments"] = assignments
            orch["status"] = overall
            orch["updated_at"] = _iso(utc_now())
            self._web_chats.merge_pinned(
                caller,
                chat_id=cid,
                pinned_updates={
                    "workflow_stage": f"ORCHESTRATOR_{overall}",
                    "orchestrator": orch,
                },
            )
            return {
                "chat_id": cid,
                "project_id": project_id,
                "agent_id": effective_agent,
                "job_status": norm_status,
                "turn_seq": turn_seq,
                "unlocked_accounts": unlocked,
                "orchestrator_status": overall,
            }
