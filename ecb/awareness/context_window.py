"""Token-budgeted Shared Context Window stored hot in Redis and durably in SurrealDB.

Lets ChatGPT Web, Claude Web, Gemini Web, and Antigravity IDE switch seamlessly using
compact pinned state + rolling summary + delta turns (`since_seq`), avoiding full-transcript
re-sends while surviving Redis restarts/flushes automatically.
"""

from __future__ import annotations

import contextlib
import json
import threading
from datetime import UTC, datetime
from typing import Any

from adapters.surrealdb.client import SurrealDatabase
from ecb.awareness.models import redact_secrets
from ecb.awareness.redis_coord import RedisCoordinator
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, DomainError
from ecb.domain.models import new_uuid, utc_now
from ecb.security.context import CallerContext

_STATE = "shared_context_state"
_TURNS = "shared_context_turns"
_COUNTERS = "tunnel_counters"


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def estimate_tokens(value: Any) -> int:
    """Fast deterministic ~4 chars/token estimate (explicitly labeled as an estimate)."""
    raw = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), default=str)
    return max(1, (len(raw) + 3) // 4) if raw else 0


def _compute_github_freshness(
    pinned: dict[str, Any] | None, *, max_age_seconds: int, now_utc: datetime | None = None
) -> dict[str, Any]:
    """Evaluate pinned GitHub snapshot freshness at READ time (always returned on delta reads)."""
    gh = (pinned or {}).get("github_state") if isinstance(pinned, dict) else None
    if not isinstance(gh, dict):
        return {
            "status": "missing",
            "branch": None,
            "head_sha": None,
            "head_status": "unknown",
            "fetched_at": None,
            "age_seconds": None,
            "max_age_seconds": max_age_seconds,
            "warning": "No GitHub snapshot pinned yet; call github_status(sync_to_window=true).",
        }
    fetched_raw = gh.get("fetched_at")
    head_sha = gh.get("head_sha")
    head_status = str(gh.get("head_status") or ("verified" if head_sha else "unknown"))
    branch = gh.get("branch") or (pinned or {}).get("branch")
    age_seconds: float | None = None
    if isinstance(fetched_raw, str) and fetched_raw.strip():
        try:
            parsed = datetime.fromisoformat(fetched_raw.replace("Z", "+00:00"))
            ref_now = (now_utc or utc_now()).astimezone(UTC)
            age_seconds = round(max(0.0, (ref_now - parsed.astimezone(UTC)).total_seconds()), 1)
        except ValueError:
            age_seconds = None

    if head_status != "verified" or not head_sha:
        return {
            "status": "head_unknown",
            "branch": branch,
            "head_sha": None,
            "head_status": "unknown",
            "fetched_at": fetched_raw,
            "age_seconds": age_seconds,
            "max_age_seconds": max_age_seconds,
            "warning": gh.get("head_error")
            or "Branch HEAD lookup failed or missing; do not assume prior SHA is current.",
        }
    if age_seconds is None or age_seconds > max_age_seconds:
        return {
            "status": "stale",
            "branch": branch,
            "head_sha": head_sha,
            "head_status": "verified",
            "fetched_at": fetched_raw,
            "age_seconds": age_seconds,
            "max_age_seconds": max_age_seconds,
            "warning": (
                f"GitHub snapshot age ({age_seconds}s) exceeds max_age_seconds "
                f"({max_age_seconds}s) or lacks fetched_at; re-run github_status."
            ),
        }
    return {
        "status": "fresh",
        "branch": branch,
        "head_sha": head_sha,
        "head_status": "verified",
        "fetched_at": fetched_raw,
        "age_seconds": age_seconds,
        "max_age_seconds": max_age_seconds,
        "warning": None,
    }


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out.pop("id", None)
    return out


class SharedContextWindowService:
    """Redis-backed hot shared context window with durable SurrealDB rebuild."""

    def __init__(
        self,
        settings: Settings,
        surreal_db: SurrealDatabase,
        redis_coord: RedisCoordinator | None = None,
    ) -> None:
        self._settings = settings
        self._db = surreal_db
        self._redis = redis_coord or RedisCoordinator(settings)
        self._lock = threading.RLock()

    def close(self) -> None:
        self._redis.close()

    @staticmethod
    def _require_access(caller: CallerContext, project_id: str) -> None:
        if not caller.can_access_project(project_id):
            raise AuthorizationError(
                f"Client '{caller.client_id}' is not authorized for project '{project_id}'."
            )

    @staticmethod
    def _require_writer(caller: CallerContext, project_id: str) -> None:
        SharedContextWindowService._require_access(caller, project_id)
        if caller.is_admin:
            return
        if not caller.roles or caller.roles == frozenset({Role.READER}):
            raise AuthorizationError("Read-only clients cannot mutate shared context window.")

    @staticmethod
    def _pinned_key(project_id: str) -> str:
        return f"circuit:ctx:{project_id}:pinned"

    @staticmethod
    def _summary_key(project_id: str) -> str:
        return f"circuit:ctx:{project_id}:summary"

    @staticmethod
    def _turns_key(project_id: str) -> str:
        return f"circuit:ctx:{project_id}:turns"

    @staticmethod
    def _wakeup_channel(project_id: str) -> str:
        return f"circuit:ctx:{project_id}:wakeup"

    def _next_seq(self, project_id: str) -> int:
        cid = f"shared_ctx:{project_id}"
        with self._lock:
            results = self._db.execute_transaction(
                [f"UPSERT type::thing('{_COUNTERS}', $cid) SET seq += 1 RETURN AFTER"],
                {"cid": cid},
            )
            if results and isinstance(results[0], list) and results[0]:
                return int(results[0][0]["seq"])
            if results and isinstance(results[0], dict) and "seq" in results[0]:
                return int(results[0]["seq"])
            raise RuntimeError(f"Failed to allocate shared context sequence for '{project_id}'.")

    def _load_state_db(self, project_id: str) -> dict[str, Any]:
        rows = self._db.query_rows(
            f"SELECT * FROM type::thing('{_STATE}', $pid);",
            {"pid": project_id},
        )
        if rows:
            return _clean_row(rows[0])
        return {
            "project_id": project_id,
            "pinned": {},
            "pinned_version": 0,
            "summary": "",
            "summary_version": 0,
            "latest_seq": 0,
            "compacted_up_to_seq": 0,
            "total_turns_tokens_est": 0,
            "updated_at": _iso(utc_now()),
        }

    def _save_state_db(self, state: dict[str, Any]) -> None:
        self._db.query_checked(
            f"UPSERT type::thing('{_STATE}', $pid) CONTENT $data;",
            {"pid": state["project_id"], "data": state},
        )

    def _sync_state_to_redis(self, project_id: str, state: dict[str, Any]) -> bool:
        client = self._redis._get_client()
        if client is None:
            return False
        try:
            pinned_blob = {
                "pinned": state.get("pinned", {}),
                "pinned_version": int(state.get("pinned_version", 0)),
                "latest_seq": int(state.get("latest_seq", 0)),
                "compacted_up_to_seq": int(state.get("compacted_up_to_seq", 0)),
                "summary_version": int(state.get("summary_version", 0)),
                "total_turns_tokens_est": int(state.get("total_turns_tokens_est", 0)),
            }
            client.set(self._pinned_key(project_id), json.dumps(pinned_blob, default=str))
            client.set(self._summary_key(project_id), str(state.get("summary", "")))
            return True
        except Exception:
            return False

    def _push_turn_to_redis(self, project_id: str, turn: dict[str, Any]) -> bool:
        client = self._redis._get_client()
        if client is None:
            return False
        try:
            client.xadd(
                self._turns_key(project_id),
                {
                    "turn_seq": str(turn["turn_seq"]),
                    "payload": json.dumps(turn, default=str),
                },
                maxlen=self._settings.awareness_context_keep_last_n,
                approximate=False,
            )
            with contextlib.suppress(Exception):
                client.publish(
                    self._wakeup_channel(project_id),
                    json.dumps(
                        {
                            "turn_seq": turn["turn_seq"],
                            "agent_id": turn["agent_id"],
                            "provider": turn["provider"],
                        }
                    ),
                )
            return True
        except Exception:
            return False

    def _rebuild_redis_from_db(self, project_id: str, state: dict[str, Any]) -> bool:
        client = self._redis._get_client()
        if client is None:
            return False
        keep_n = self._settings.awareness_context_keep_last_n
        recent_rows = self._db.query_rows(
            f"SELECT * FROM {_TURNS} WHERE project_id = $pid "
            "ORDER BY turn_seq DESC LIMIT $lim;",
            {"pid": project_id, "lim": keep_n},
        )
        recent = [_clean_row(r) for r in reversed(recent_rows)]
        try:
            self._sync_state_to_redis(project_id, state)
            client.delete(self._turns_key(project_id))
            for turn in recent:
                client.xadd(
                    self._turns_key(project_id),
                    {
                        "turn_seq": str(turn["turn_seq"]),
                        "payload": json.dumps(turn, default=str),
                    },
                    maxlen=keep_n,
                    approximate=False,
                )
            return True
        except Exception:
            return False

    def append_turn(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        agent_id: str,
        role: str,
        content: str,
        provider: str = "unknown",
        pinned_updates: dict[str, Any] | None = None,
        summary_update: str | None = None,
        idempotency_key: str | None = None,
        chat_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a redacted turn durably in SurrealDB and update the hot Redis context window."""
        self._require_writer(caller, project_id)
        safe_content = str(redact_secrets(content))
        if len(safe_content.encode("utf-8")) > self._settings.awareness_max_payload_bytes:
            raise DomainError(
                "Shared context turn exceeds awareness_max_payload_bytes.",
                code="PAYLOAD_TOO_LARGE",
            )
        idem = (idempotency_key or new_uuid()).strip()

        # Idempotency check BEFORE mutating sequence or state!
        existing = self._db.query_rows(
            f"SELECT * FROM {_TURNS} WHERE project_id = $pid "
            "AND actor_client_id = $cid AND idempotency_key = $ik LIMIT 1;",
            {"pid": project_id, "cid": caller.client_id, "ik": idem},
        )
        if existing:
            state_now = self._load_state_db(project_id)
            return {
                "duplicate": True,
                "turn": _clean_row(existing[0]),
                "cursor": int(state_now.get("latest_seq", 0)),
                "redis_synced": bool(self._redis.health().get("available")),
            }

        now = utc_now()
        seq = self._next_seq(project_id)
        tok_est = estimate_tokens(safe_content)
        turn = {
            "turn_id": new_uuid(),
            "project_id": project_id,
            "turn_seq": seq,
            "agent_id": agent_id.strip()[:128],
            "actor_client_id": caller.client_id,
            "provider": provider.strip()[:64],
            "role": role.strip()[:32],
            "content": safe_content,
            "token_est": tok_est,
            "idempotency_key": idem,
            "created_at": _iso(now),
        }
        if chat_id is not None:
            turn["chat_id"] = chat_id.strip()[:64]
        self._db.query_checked(
            f"CREATE type::thing('{_TURNS}', $tid) CONTENT $data;",
            {"tid": turn["turn_id"], "data": turn},
        )

        state = self._load_state_db(project_id)
        state["latest_seq"] = max(int(state.get("latest_seq", 0)), seq)
        state["total_turns_tokens_est"] = int(state.get("total_turns_tokens_est", 0)) + tok_est
        if pinned_updates:
            merged = dict(state.get("pinned", {}))
            merged.update(redact_secrets(pinned_updates))
            state["pinned"] = merged
            state["pinned_version"] = int(state.get("pinned_version", 0)) + 1
        if summary_update is not None:
            cap = self._settings.awareness_context_max_summary_chars
            state["summary"] = str(redact_secrets(summary_update))[:cap]
            state["summary_version"] = int(state.get("summary_version", 0)) + 1
        state["updated_at"] = _iso(now)
        self._save_state_db(state)

        state_ok = self._sync_state_to_redis(project_id, state)
        turn_ok = self._push_turn_to_redis(project_id, turn)
        return {
            "duplicate": False,
            "turn": turn,
            "cursor": state["latest_seq"],
            "pinned_version": int(state.get("pinned_version", 0)),
            "summary_version": int(state.get("summary_version", 0)),
            "redis_synced": bool(state_ok and turn_ok),
        }

    def get_window(
        self,
        caller: CallerContext,
        project_id: str,
        *,
        since_seq: int = 0,
        max_tokens: int | None = None,
        include_pinned: bool | None = None,
        include_summary: bool | None = None,
        known_pinned_version: int | None = None,
        known_summary_version: int | None = None,
    ) -> dict[str, Any]:
        """Return token-budgeted live view of the shared context window (delta when since_seq>0)."""
        self._require_access(caller, project_id)
        budget = max_tokens or self._settings.awareness_context_max_tokens
        after = max(0, since_seq)
        source = "redis_hot"
        state_meta: dict[str, Any] | None = None
        summary_text = ""
        hot_turns: list[dict[str, Any]] | None = None

        client = self._redis._get_client()
        if client is not None:
            try:
                raw_pin = client.get(self._pinned_key(project_id))
                raw_sum = client.get(self._summary_key(project_id))
                entries = client.xrange(self._turns_key(project_id), min="-", max="+")
                if raw_pin is not None and raw_sum is not None:
                    state_meta = dict(json.loads(raw_pin))
                    summary_text = str(raw_sum)
                    hot_turns = [
                        dict(json.loads(fields["payload"]))
                        for _sid, fields in entries
                        if fields.get("payload")
                    ]
            except Exception:
                state_meta = None
                hot_turns = None

        # Rebuild Redis transparently from SurrealDB if Redis was empty, wiped, or down.
        db_state = self._load_state_db(project_id)
        db_latest = int(db_state.get("latest_seq", 0))
        redis_stale = (
            state_meta is None
            or hot_turns is None
            or int(state_meta.get("latest_seq", 0)) < db_latest
        )
        if redis_stale:
            rebuilt = self._rebuild_redis_from_db(project_id, db_state)
            source = "surrealdb_rebuilt" if rebuilt else "surrealdb_fallback"
            state_meta = {
                "pinned": db_state.get("pinned", {}),
                "pinned_version": int(db_state.get("pinned_version", 0)),
                "latest_seq": db_latest,
                "compacted_up_to_seq": int(db_state.get("compacted_up_to_seq", 0)),
                "summary_version": int(db_state.get("summary_version", 0)),
                "total_turns_tokens_est": int(db_state.get("total_turns_tokens_est", 0)),
            }
            summary_text = str(db_state.get("summary", ""))
            rows = self._db.query_rows(
                f"SELECT * FROM {_TURNS} WHERE project_id = $pid "
                "AND turn_seq > $after ORDER BY turn_seq ASC;",
                {"pid": project_id, "after": after},
            )
            candidate_turns = [_clean_row(r) for r in rows]
        else:
            assert hot_turns is not None
            # Check if caller asks for turns older than the trimmed Redis ring window
            min_hot = min((int(t["turn_seq"]) for t in hot_turns), default=db_latest + 1)
            if after > 0 and after + 1 < min_hot:
                rows = self._db.query_rows(
                    f"SELECT * FROM {_TURNS} WHERE project_id = $pid "
                    "AND turn_seq > $after ORDER BY turn_seq ASC;",
                    {"pid": project_id, "after": after},
                )
                candidate_turns = [_clean_row(r) for r in rows]
                source = "surrealdb_fallback"
            else:
                candidate_turns = [t for t in hot_turns if int(t.get("turn_seq", 0)) > after]

        assert state_meta is not None
        pin_ver = int(state_meta.get("pinned_version", 0))
        sum_ver = int(state_meta.get("summary_version", 0))

        # Smart delta defaults: omit unchanged pinned/summary when since_seq > 0
        pinned_changed = known_pinned_version is not None and known_pinned_version < pin_ver
        summary_changed = known_summary_version is not None and known_summary_version < sum_ver
        want_pinned = (
            include_pinned if include_pinned is not None else (after == 0 or pinned_changed)
        )
        want_summary = (
            include_summary if include_summary is not None else (after == 0 or summary_changed)
        )

        pinned_out = state_meta.get("pinned", {}) if want_pinned else None
        summary_out = summary_text if want_summary else None

        used_tokens = 0
        if pinned_out:
            used_tokens += estimate_tokens(pinned_out)
        if summary_out:
            used_tokens += estimate_tokens(summary_out)

        # Keep the newest turns that fit within `budget` (always include latest 1 if non-empty)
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

        full_est = int(state_meta.get("total_turns_tokens_est", 0)) + estimate_tokens(
            state_meta.get("pinned", {})
        )
        if full_est < used_tokens:
            full_est = used_tokens
        saved = max(0, full_est - used_tokens)
        pct = round((saved / full_est) * 100.0, 1) if full_est > 0 else 0.0
        latest_cursor = int(state_meta.get("latest_seq", 0))
        empty_delta = after > 0 and len(selected) == 0
        cursor_ahead = after > latest_cursor
        github_freshness = _compute_github_freshness(
            state_meta.get("pinned"),
            max_age_seconds=self._settings.github_freshness_max_age_seconds,
        )

        return {
            "project_id": project_id,
            "source": source,
            "mode": "delta" if after > 0 else "full_window",
            "cursor": latest_cursor,
            "empty_delta": empty_delta,
            "cursor_ahead": cursor_ahead,
            "pinned_version": pin_ver,
            "summary_version": sum_ver,
            "compacted_up_to_seq": int(state_meta.get("compacted_up_to_seq", 0)),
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
        }

    def compact(
        self,
        caller: CallerContext,
        *,
        project_id: str,
        new_summary: str,
        keep_last_n: int | None = None,
    ) -> dict[str, Any]:
        """Fold older turns into rolling summary and trim hot Redis window (DB keeps archive)."""
        self._require_writer(caller, project_id)
        keep_n = max(1, keep_last_n or self._settings.awareness_context_keep_last_n)
        cap = self._settings.awareness_context_max_summary_chars
        safe_summary = str(redact_secrets(new_summary))[:cap]

        state = self._load_state_db(project_id)
        latest = int(state.get("latest_seq", 0))
        state["summary"] = safe_summary
        state["summary_version"] = int(state.get("summary_version", 0)) + 1
        state["compacted_up_to_seq"] = max(0, latest - keep_n)
        state["updated_at"] = _iso(utc_now())
        self._save_state_db(state)

        # Rebuild hot Redis stream trimmed to keep_n
        client = self._redis._get_client()
        redis_synced = False
        if client is not None:
            recent_rows = self._db.query_rows(
                f"SELECT * FROM {_TURNS} WHERE project_id = $pid "
                "ORDER BY turn_seq DESC LIMIT $lim;",
                {"pid": project_id, "lim": keep_n},
            )
            recent = [_clean_row(r) for r in reversed(recent_rows)]
            try:
                self._sync_state_to_redis(project_id, state)
                client.delete(self._turns_key(project_id))
                for turn in recent:
                    client.xadd(
                        self._turns_key(project_id),
                        {
                            "turn_seq": str(turn["turn_seq"]),
                            "payload": json.dumps(turn, default=str),
                        },
                        maxlen=keep_n,
                        approximate=False,
                    )
                redis_synced = True
            except Exception:
                redis_synced = False

        return {
            "project_id": project_id,
            "summary_version": state["summary_version"],
            "summary_tokens_est": estimate_tokens(safe_summary),
            "compacted_up_to_seq": state["compacted_up_to_seq"],
            "keep_last_n": keep_n,
            "latest_seq": latest,
            "redis_synced": redis_synced,
        }
