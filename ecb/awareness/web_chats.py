"""Persistent web-agent chat_id orchestration (`CIRCUIT connect web` / `CIRCUIT retrieve`).

Generates a durable `chat_<20 hex>` hash on initial connection to SurrealDB and reuses it
across ChatGPT Web, Claude Web, Gemini Web, and local IDEs until explicitly deleted via
`delete_chat`. Unlike 5-minute ephemeral `cir_` pairing codes, `chat_` identities never
auto-expire and remain retrievable across restarts and Redis flushes.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from adapters.github.gh_cli import GitHubCliAdapter
from adapters.surrealdb.client import SurrealDatabase
from ecb.awareness.context_window import (
    SharedContextWindowService,
    _compute_github_freshness,
    _iso,
    estimate_tokens,
)
from ecb.awareness.models import redact_secrets
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, NotFoundError, ValidationDomainError
from ecb.domain.models import new_uuid, utc_now
from ecb.security.context import CallerContext

_WEB_CHATS = "web_chats"
_TURNS = "shared_context_turns"
_CHAT_ID_RE = re.compile(r"^chat_[0-9a-f]{12,40}$")


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out.pop("id", None)
    return out


def _validate_chat_id(chat_id: str) -> str:
    cleaned = chat_id.strip().strip('"').strip("'").lower()
    if not _CHAT_ID_RE.match(cleaned):
        raise ValidationDomainError(
            f"Invalid chat_id '{chat_id}' (expected format 'chat_<hex>')."
        )
    return cleaned


def _generate_chat_id(project_id: str, created_at_iso: str) -> str:
    seed = f"{project_id}|{created_at_iso}|{new_uuid()}"
    return f"chat_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:20]}"


def _build_directive(project_id: str, cid: str, pinned: dict[str, Any] | None) -> str:
    orch = (pinned or {}).get("orchestrator") if isinstance(pinned, dict) else None
    if isinstance(orch, dict):
        st = str(orch.get("status") or "")
        if st == "AWAITING_ASSIGNMENTS":
            return (
                "ORCHESTRATOR GATE: Do NOT start work yet. Show the user every connected account "
                "in `pinned.orchestrator.connected_accounts` and ask them to assign each account "
                "either `work` (job description) or `idle`, then call `orchestrator_assign`."
            )
        if st == "RUNNING":
            return (
                f"AUTONOMOUS LOOP RUNNING: Call `orchestrator_tick(chat_id='{cid}', "
                "agent_id='<your-account-id>')`. If `action=='STAY_IDLE'`, stay parked; "
                "if `action=='WAIT'`, report pending dependencies; if `action=='EXECUTE_JOB'`, "
                "execute your assigned job and call `orchestrator_complete` with real results."
            )
        if st == "COMPLETE":
            return "ORCHESTRATOR COMPLETE: All non-idle assigned jobs are finished."
        if st == "HALTED_FAILED":
            return (
                "ORCHESTRATOR HALTED_FAILED: A job failed. Report the error from "
                "`pinned.orchestrator.assignments` and ask the user how to proceed."
            )
    return (
        "AUTONOMOUS HANDOFF: Do NOT ask the user to repeat instructions. "
        "Read `pinned.roles` and the latest `turns`, identify which role matches YOU, and "
        "IMMEDIATELY execute your assigned stage if its prerequisite turn is present. "
        "When finished, publish your full output via "
        f"`context_window_append(project_id='{project_id}', chat_id='{cid}', ...)` "
        "and update `pinned_updates={'workflow_stage': '<next_stage>'}`. "
        "If your prerequisite stage is not complete yet, state plainly which agent/stage "
        "must finish first and do not fabricate missing inputs."
    )


class WebChatService:
    """Connects web agents to SurrealDB + Redis + GitHub under a persistent hash chat_id."""

    def __init__(
        self,
        settings: Settings,
        surreal_db: SurrealDatabase,
        shared_context: SharedContextWindowService,
        redis_coord: RedisCoordinator | None = None,
        gh_cli: GitHubCliAdapter | None = None,
    ) -> None:
        self._settings = settings
        self._db = surreal_db
        self._shared_context = shared_context
        self._redis = redis_coord or shared_context._redis
        self._gh = gh_cli or GitHubCliAdapter()

    @staticmethod
    def _require_access(caller: CallerContext, project_id: str) -> None:
        if not caller.can_access_project(project_id):
            raise AuthorizationError(
                f"Client '{caller.client_id}' is not authorized for project '{project_id}'."
            )

    @staticmethod
    def _require_writer(caller: CallerContext, project_id: str) -> None:
        WebChatService._require_access(caller, project_id)
        if caller.is_admin:
            return
        if not caller.roles or caller.roles == frozenset({Role.READER}):
            raise AuthorizationError("Read-only clients cannot modify web chats.")

    @staticmethod
    def _state_key(chat_id: str) -> str:
        return f"circuit:chat:{chat_id}:state"

    @staticmethod
    def _turns_key(chat_id: str) -> str:
        return f"circuit:chat:{chat_id}:turns"

    def _load_chat_db(self, chat_id: str) -> dict[str, Any] | None:
        rows = self._db.query_rows(
            f"SELECT * FROM {_WEB_CHATS} WHERE chat_id = $cid LIMIT 1;",
            {"cid": chat_id},
        )
        return _clean_row(rows[0]) if rows else None

    def _latest_active_chat_db(self, project_id: str) -> dict[str, Any] | None:
        rows = self._db.query_rows(
            f"SELECT * FROM {_WEB_CHATS} "
            "WHERE project_id = $pid AND status = 'ACTIVE' "
            "ORDER BY created_at DESC LIMIT 1;",
            {"pid": project_id},
        )
        return _clean_row(rows[0]) if rows else None

    def _save_chat_db(self, chat: dict[str, Any]) -> None:
        cid = str(chat["chat_id"])
        self._db.query_checked(
            f"UPSERT type::thing('{_WEB_CHATS}', $cid) CONTENT $data;",
            {"cid": cid, "data": chat},
        )

    def _sync_chat_to_redis(
        self, chat: dict[str, Any], turns: list[dict[str, Any]] | None = None
    ) -> bool:
        client = self._redis._get_client()
        if client is None:
            return False
        cid = str(chat["chat_id"])
        keep_n = self._settings.awareness_context_keep_last_n
        try:
            state_blob = {
                "chat_id": cid,
                "project_id": chat["project_id"],
                "title": chat.get("title", ""),
                "status": chat.get("status", "ACTIVE"),
                "pinned": chat.get("pinned", {}),
                "pinned_version": int(chat.get("pinned_version", 0)),
                "summary": chat.get("summary", ""),
                "summary_version": int(chat.get("summary_version", 0)),
                "latest_seq": int(chat.get("latest_seq", 0)),
                "total_turns_tokens_est": int(chat.get("total_turns_tokens_est", 0)),
                "connected_agents": chat.get("connected_agents", []),
                "github_repo": chat.get("github_repo"),
                "github_branch": chat.get("github_branch"),
                "updated_at": chat.get("updated_at"),
            }
            client.set(self._state_key(cid), json.dumps(state_blob, default=str))
            if turns is not None:
                client.delete(self._turns_key(cid))
                for t in turns[-keep_n:]:
                    client.xadd(
                        self._turns_key(cid),
                        {"turn_seq": str(t["turn_seq"]), "payload": json.dumps(t, default=str)},
                        maxlen=keep_n,
                        approximate=False,
                    )
            return True
        except Exception:
            return False

    def _purge_chat_redis(self, chat_id: str) -> bool:
        client = self._redis._get_client()
        if client is None:
            return False
        try:
            client.delete(self._state_key(chat_id), self._turns_key(chat_id))
            return True
        except Exception:
            return False

    @staticmethod
    def _upsert_agent(
        agents: list[dict[str, Any]], *, agent_id: str, provider: str, now_iso: str
    ) -> list[dict[str, Any]]:
        safe_id = agent_id.strip()[:128]
        safe_provider = provider.strip()[:64] or "web"
        out: list[dict[str, Any]] = []
        found = False
        for item in agents:
            if item.get("agent_id") == safe_id:
                out.append(
                    {
                        **item,
                        "provider": safe_provider,
                        "last_seen": now_iso,
                    }
                )
                found = True
            else:
                out.append(dict(item))
        if not found:
            out.append(
                {
                    "agent_id": safe_id,
                    "provider": safe_provider,
                    "joined_at": now_iso,
                    "last_seen": now_iso,
                }
            )
        return out

    def _load_chat_turns_db(self, project_id: str, chat_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_rows(
            f"SELECT * FROM {_TURNS} WHERE project_id = $pid AND chat_id = $cid "
            "ORDER BY turn_seq ASC;",
            {"pid": project_id, "cid": chat_id},
        )
        return [_clean_row(r) for r in rows]

    def _fetch_github_status(self, repo: str | None, branch: str | None) -> dict[str, Any]:
        if not repo:
            return {
                "available": False,
                "repo": None,
                "branch": branch,
                "head_sha": None,
                "head_status": "unknown",
                "head_error": "No GitHub repository configured on project.",
                "fetched_at": _iso(utc_now()),
            }
        try:
            return self._gh.repo_status(repo, branch=branch, run_limit=5)
        except Exception as exc:
            return {
                "available": False,
                "repo": repo,
                "branch": branch,
                "head_sha": None,
                "head_status": "unknown",
                "head_error": str(redact_secrets(str(exc)))[:300],
                "fetched_at": _iso(utc_now()),
            }

    def _databases_status(self, context_source: str) -> dict[str, Any]:
        redis_health = self._redis.health()
        return {
            "surrealdb": {
                "connected": True,
                "binding": "127.0.0.1:8010",
            },
            "redis": redis_health,
            "context_source": context_source,
        }

    def connect_web(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        repo: str | None = None,
        branch: str | None = None,
        title: str = "Shared web session",
        agent_id: str | None = None,
        provider: str = "web",
        chat_id: str | None = None,
        new_chat: bool = False,
    ) -> dict[str, Any]:
        """Connect calling web agent to SurrealDB + Redis + GitHub and return persistent chat_id."""
        self._require_writer(caller, project_id)
        now = utc_now()
        now_iso = _iso(now)
        safe_title = str(redact_secrets(title)).strip()[:160] or "Shared web session"
        effective_agent = (agent_id or caller.client_id).strip()[:128]

        reused = False
        chat: dict[str, Any] | None = None
        if chat_id is not None:
            cid = _validate_chat_id(chat_id)
            existing = self._load_chat_db(cid)
            if existing is None:
                raise NotFoundError(f"Chat '{cid}' not found.")
            self._require_writer(caller, str(existing["project_id"]))
            if existing.get("status") != "ACTIVE":
                raise NotFoundError(f"Chat '{cid}' was deleted.")
            chat = existing
            reused = True
        elif not new_chat:
            existing = self._latest_active_chat_db(project_id)
            if existing is not None:
                chat = existing
                reused = True

        target_repo = repo or (chat.get("github_repo") if chat else None) or (
            self._settings.github_repo
        )
        target_branch = branch or (chat.get("github_branch") if chat else None)
        gh_status = self._fetch_github_status(target_repo, target_branch)

        pinned_updates: dict[str, Any] = {
            "github_state": gh_status,
            "branch": gh_status.get("branch"),
            "head_sha": gh_status.get("head_sha"),
        }

        if chat is None:
            cid = _generate_chat_id(project_id, now_iso)
            chat = {
                "chat_id": cid,
                "project_id": project_id,
                "title": safe_title,
                "status": "ACTIVE",
                "created_by_client_id": caller.client_id,
                "connected_agents": self._upsert_agent(
                    [], agent_id=effective_agent, provider=provider, now_iso=now_iso
                ),
                "github_repo": gh_status.get("repo") or target_repo,
                "github_branch": gh_status.get("branch") or target_branch,
                "pinned": redact_secrets(pinned_updates),
                "pinned_version": 1,
                "summary": "",
                "summary_version": 0,
                "latest_seq": 0,
                "total_turns_tokens_est": 0,
                "created_at": now_iso,
                "updated_at": now_iso,
                "deleted_at": None,
                "deleted_by": None,
            }
        else:
            merged_pin = dict(chat.get("pinned", {}))
            merged_pin.update(redact_secrets(pinned_updates))
            chat["pinned"] = merged_pin
            chat["pinned_version"] = int(chat.get("pinned_version", 0)) + 1
            chat["github_repo"] = gh_status.get("repo") or target_repo
            chat["github_branch"] = gh_status.get("branch") or target_branch
            chat["connected_agents"] = self._upsert_agent(
                list(chat.get("connected_agents", [])),
                agent_id=effective_agent,
                provider=provider,
                now_iso=now_iso,
            )
            chat["updated_at"] = now_iso

        cid = str(chat["chat_id"])
        turn_res = self._shared_context.append_turn(
            caller,
            project_id=project_id,
            agent_id=effective_agent,
            provider=provider,
            role="system",
            content=(
                f"CIRCUIT connect web ({'reused' if reused else 'created'} {cid}): "
                f"repo={gh_status.get('repo')} branch={gh_status.get('branch')} "
                f"head={gh_status.get('head_sha') or 'UNKNOWN'} "
                f"head_status={gh_status.get('head_status')}"
            ),
            pinned_updates=pinned_updates,
            chat_id=cid,
        )
        turn = dict(turn_res["turn"])
        chat["latest_seq"] = max(int(chat.get("latest_seq", 0)), int(turn["turn_seq"]))
        chat["total_turns_tokens_est"] = int(chat.get("total_turns_tokens_est", 0)) + int(
            turn.get("token_est", 0)
        )
        self._save_chat_db(chat)

        all_turns = self._load_chat_turns_db(project_id, cid)
        redis_synced = self._sync_chat_to_redis(chat, all_turns)
        freshness = _compute_github_freshness(
            chat.get("pinned"),
            max_age_seconds=self._settings.github_freshness_max_age_seconds,
        )
        source = "redis_hot" if redis_synced else "surrealdb_fallback"
        return {
            "chat_id": cid,
            "reused_existing_chat": reused,
            "project_id": project_id,
            "title": chat["title"],
            "status": chat["status"],
            "cursor": int(chat["latest_seq"]),
            "connected_agents": chat["connected_agents"],
            "databases": self._databases_status(source),
            "github_freshness": freshness,
            "retrieve_command": f"CIRCUIT retrieve {cid}",
            "paste_prompt": f"CIRCUIT retrieve {cid}",
            "note": (
                "Persistent chat_id stays valid until explicitly deleted via delete_chat. "
                "Paste 'CIRCUIT retrieve "
                f"{cid}' into any other web agent (ChatGPT / Claude / Gemini Web) "
                "to attach to the exact same DB + Redis + GitHub state."
            ),
        }

    def retrieve_chat(
        self,
        caller: CallerContext,
        *,
        chat_id: str,
        since_seq: int = 0,
        max_tokens: int | None = None,
        refresh_github: bool = False,
        agent_id: str | None = None,
        provider: str = "web",
        include_pinned: bool | None = None,
        include_summary: bool | None = None,
        expected_project_id: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve an existing non-deleted chat by persistent hash chat_id."""
        cid = _validate_chat_id(chat_id)
        chat = self._load_chat_db(cid)
        if chat is None:
            raise NotFoundError(f"Chat '{cid}' not found.")
        project_id = str(chat["project_id"])
        self._require_access(caller, project_id)
        if expected_project_id is not None and project_id != expected_project_id:
            raise NotFoundError(f"Chat '{cid}' not found in project '{expected_project_id}'.")
        if chat.get("status") != "ACTIVE":
            raise NotFoundError(f"Chat '{cid}' was deleted and cannot be retrieved.")

        now_iso = _iso(utc_now())
        is_writer = caller.is_admin or (
            bool(caller.roles) and caller.roles != frozenset({Role.READER})
        )
        effective_agent = (agent_id or caller.client_id).strip()[:128]
        mutated = False

        if refresh_github and is_writer:
            gh_status = self._fetch_github_status(
                chat.get("github_repo") or self._settings.github_repo,
                chat.get("github_branch"),
            )
            merged_pin = dict(chat.get("pinned", {}))
            merged_pin.update(
                redact_secrets(
                    {
                        "github_state": gh_status,
                        "branch": gh_status.get("branch"),
                        "head_sha": gh_status.get("head_sha"),
                    }
                )
            )
            chat["pinned"] = merged_pin
            chat["pinned_version"] = int(chat.get("pinned_version", 0)) + 1
            chat["github_repo"] = gh_status.get("repo") or chat.get("github_repo")
            chat["github_branch"] = gh_status.get("branch") or chat.get("github_branch")
            mutated = True

        if is_writer:
            chat["connected_agents"] = self._upsert_agent(
                list(chat.get("connected_agents", [])),
                agent_id=effective_agent,
                provider=provider,
                now_iso=now_iso,
            )
            chat["updated_at"] = now_iso
            mutated = True

        # Check Redis hot cache BEFORE writing heartbeat metadata so `source` truthfully
        # reports `redis_hot` when Redis already held fresh state (vs `surrealdb_rebuilt`).
        db_turns = self._load_chat_turns_db(project_id, cid)
        db_latest = max((int(t.get("turn_seq", 0)) for t in db_turns), default=0)
        if db_latest > int(chat.get("latest_seq", 0)):
            chat["latest_seq"] = db_latest
            chat["total_turns_tokens_est"] = sum(
                int(t.get("token_est", estimate_tokens(t.get("content", "")))) for t in db_turns
            )
            mutated = True

        source = "redis_hot"
        hot_state: dict[str, Any] | None = None
        hot_turns: list[dict[str, Any]] | None = None
        client = self._redis._get_client()
        if client is not None:
            try:
                raw_state = client.get(self._state_key(cid))
                entries = client.xrange(self._turns_key(cid), min="-", max="+")
                if raw_state is not None:
                    hot_state = dict(json.loads(raw_state))
                    hot_turns = [
                        dict(json.loads(fields["payload"]))
                        for _sid, fields in entries
                        if fields.get("payload")
                    ]
            except Exception:
                hot_state = None
                hot_turns = None

        after = max(0, since_seq)
        stale_redis = (
            hot_state is None
            or hot_turns is None
            or int(hot_state.get("latest_seq", 0)) < db_latest
            or int(hot_state.get("pinned_version", 0)) < int(chat.get("pinned_version", 0))
        )
        if stale_redis:
            rebuilt = self._sync_chat_to_redis(chat, db_turns)
            source = "surrealdb_rebuilt" if rebuilt else "surrealdb_fallback"
            candidate_turns = [t for t in db_turns if int(t.get("turn_seq", 0)) > after]
        else:
            assert hot_turns is not None
            min_hot = min((int(t["turn_seq"]) for t in hot_turns), default=db_latest + 1)
            if after > 0 and after + 1 < min_hot:
                candidate_turns = [t for t in db_turns if int(t.get("turn_seq", 0)) > after]
                source = "surrealdb_fallback"
            else:
                candidate_turns = [t for t in hot_turns if int(t.get("turn_seq", 0)) > after]

        if mutated:
            self._save_chat_db(chat)
            if not stale_redis:
                self._sync_chat_to_redis(chat, None)

        budget = max_tokens or self._settings.awareness_context_max_tokens
        want_pinned = include_pinned if include_pinned is not None else (after == 0)
        want_summary = include_summary if include_summary is not None else (after == 0)
        pinned_out = chat.get("pinned", {}) if want_pinned else None
        summary_out = str(chat.get("summary", "")) if want_summary else None

        used_tokens = 0
        if pinned_out:
            used_tokens += estimate_tokens(pinned_out)
        if summary_out:
            used_tokens += estimate_tokens(summary_out)

        selected: list[dict[str, Any]] = []
        omitted = 0
        for turn in reversed(candidate_turns):
            t_tok = int(turn.get("token_est", estimate_tokens(turn.get("content", ""))))
            if selected and used_tokens + t_tok > budget:
                omitted += 1
                continue
            selected.append(turn)
            used_tokens += t_tok
        selected.reverse()

        full_est = int(chat.get("total_turns_tokens_est", 0)) + estimate_tokens(
            chat.get("pinned", {})
        )
        if full_est < used_tokens:
            full_est = used_tokens
        saved = max(0, full_est - used_tokens)
        pct = round((saved / full_est) * 100.0, 1) if full_est > 0 else 0.0
        latest_cursor = int(chat.get("latest_seq", 0))
        github_freshness = _compute_github_freshness(
            chat.get("pinned"),
            max_age_seconds=self._settings.github_freshness_max_age_seconds,
        )

        return {
            "chat_id": cid,
            "project_id": project_id,
            "title": chat.get("title", ""),
            "status": chat.get("status", "ACTIVE"),
            "created_at": chat.get("created_at"),
            "updated_at": chat.get("updated_at"),
            "connected_agents": chat.get("connected_agents", []),
            "databases": self._databases_status(source),
            "mode": "delta" if after > 0 else "full_window",
            "cursor": latest_cursor,
            "empty_delta": after > 0 and len(selected) == 0,
            "cursor_ahead": after > latest_cursor,
            "pinned_version": int(chat.get("pinned_version", 0)),
            "summary_version": int(chat.get("summary_version", 0)),
            "github_freshness": github_freshness,
            "pinned": pinned_out,
            "summary": summary_out,
            "turns": selected,
            "omitted_turns_due_to_budget": omitted,
            "token_metrics": {
                "budget": budget,
                "full_transcript_tokens_est": full_est,
                "returned_tokens_est": used_tokens,
                "tokens_saved_est": saved,
                "savings_pct": pct,
                "savings_basis": (
                    "delta_assumes_caller_holds_prior_state" if after > 0 else "full_window"
                ),
            },
            "next_step": f"CIRCUIT retrieve {cid}",
            "autonomous_directive": _build_directive(project_id, cid, chat.get("pinned")),
        }

    def delete_chat(
        self,
        caller: CallerContext,
        *,
        chat_id: str,
        expected_project_id: str | None = None,
    ) -> dict[str, Any]:
        """Soft-delete a persistent chat_id in SurrealDB and purge its hot Redis keys."""
        cid = _validate_chat_id(chat_id)
        chat = self._load_chat_db(cid)
        if chat is None:
            raise NotFoundError(f"Chat '{cid}' not found.")
        project_id = str(chat["project_id"])
        self._require_writer(caller, project_id)
        if expected_project_id is not None and project_id != expected_project_id:
            raise NotFoundError(f"Chat '{cid}' not found in project '{expected_project_id}'.")
        already_deleted = chat.get("status") == "DELETED"
        now_iso = _iso(utc_now())
        if not already_deleted:
            chat["status"] = "DELETED"
            chat["deleted_at"] = now_iso
            chat["deleted_by"] = caller.client_id
            chat["updated_at"] = now_iso
            self._save_chat_db(chat)
        redis_purged = self._purge_chat_redis(cid)
        return {
            "chat_id": cid,
            "project_id": project_id,
            "status": "DELETED",
            "already_deleted": already_deleted,
            "redis_purged": redis_purged,
            "deleted_at": chat.get("deleted_at"),
            "deleted_by": chat.get("deleted_by"),
        }

    def list_chats(
        self, caller: CallerContext, project_id: str, *, include_deleted: bool = False
    ) -> list[dict[str, Any]]:
        self._require_access(caller, project_id)
        if include_deleted:
            rows = self._db.query_rows(
                f"SELECT * FROM {_WEB_CHATS} WHERE project_id = $pid ORDER BY created_at DESC;",
                {"pid": project_id},
            )
        else:
            rows = self._db.query_rows(
                f"SELECT * FROM {_WEB_CHATS} WHERE project_id = $pid AND status = 'ACTIVE' "
                "ORDER BY created_at DESC;",
                {"pid": project_id},
            )
        return [_clean_row(r) for r in rows]

    def merge_pinned(
        self, caller: CallerContext, *, chat_id: str, pinned_updates: dict[str, Any]
    ) -> None:
        """Persist `pinned_updates` directly onto a `web_chats` record (and Redis hot cache)."""
        cid = _validate_chat_id(chat_id)
        chat = self._load_chat_db(cid)
        if chat is None or chat.get("status") != "ACTIVE":
            return
        self._require_writer(caller, str(chat["project_id"]))
        merged = dict(chat.get("pinned", {}))
        merged.update(redact_secrets(pinned_updates))
        chat["pinned"] = merged
        chat["pinned_version"] = int(chat.get("pinned_version", 0)) + 1
        chat["updated_at"] = _iso(utc_now())
        self._save_chat_db(chat)
        self._sync_chat_to_redis(chat, None)
