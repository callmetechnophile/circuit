"""Idempotent SurrealDB schema definitions for all 15 ECB V0.1 entities.

Compatible with SurrealDB 2.7.x (verified live). Uses SCHEMALESS tables with
explicit UNIQUE and lookup indexes plus BM25 English full-text search indexes
on `context_records` so arbitrary JSON metadata/payloads remain flexible while
all uniqueness, idempotency, and project-scoping invariants are enforced at DB level.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from adapters.surrealdb.client import SurrealDatabase

# All 15 canonical ECB tables (sync_* tables retained for historical provenance).
ECB_TABLES: tuple[str, ...] = (
    "projects",
    "workspaces",
    "specifications",
    "decisions",
    "context_records",
    "handoffs",
    "implementation_reports",
    "test_runs",
    "experiments",
    "sync_events",
    "sync_inbox",
    "sync_conflicts",
    "audit_events",
    "client_credentials",
    "project_memberships",
    "tunnel_sessions",
    "tunnel_counters",
    "tunnel_messages",
    "tunnel_acknowledgements",
    "tunnel_delivery_attempts",
    "agent_identities",
    "agent_progress",
    "awareness_events",
    "awareness_findings",
    "shared_context_state",
    "shared_context_turns",
    "web_chats",
)

SCHEMA_STATEMENTS: tuple[str, ...] = (
    # Analyzer for deterministic English full-text search
    (
        "DEFINE ANALYZER OVERWRITE ecb_en TOKENIZERS blank, class, punct "
        "FILTERS lowercase, snowball(english);"
    ),
    # 1. projects
    "DEFINE TABLE IF NOT EXISTS projects SCHEMALESS;",
    "DEFINE INDEX IF NOT EXISTS uq_projects_slug ON TABLE projects FIELDS slug UNIQUE;",
    # 2. workspaces
    "DEFINE TABLE IF NOT EXISTS workspaces SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_workspace_path_host "
        "ON TABLE workspaces FIELDS local_path, host_label UNIQUE;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_workspaces_project_id ON TABLE workspaces FIELDS project_id;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_workspaces_repo_identity "
        "ON TABLE workspaces FIELDS repo_identity;"
    ),
    # 3. specifications
    "DEFINE TABLE IF NOT EXISTS specifications SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_spec_lineage_rev "
        "ON TABLE specifications FIELDS project_id, lineage_id, revision UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_spec_project_key_rev "
        "ON TABLE specifications FIELDS project_id, key, revision;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_spec_state ON TABLE specifications FIELDS state;",
    # 4. decisions
    "DEFINE TABLE IF NOT EXISTS decisions SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_decision_lineage_rev "
        "ON TABLE decisions FIELDS project_id, lineage_id, revision UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_decision_project_key_rev "
        "ON TABLE decisions FIELDS project_id, key, revision;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_decision_state ON TABLE decisions FIELDS state;",
    # 5. context_records + BM25 full-text search indexes
    "DEFINE TABLE IF NOT EXISTS context_records SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_context_lineage_rev "
        "ON TABLE context_records FIELDS project_id, lineage_id, revision UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_context_project_key_latest "
        "ON TABLE context_records FIELDS project_id, key, is_latest;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_context_category ON TABLE context_records FIELDS category;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_context_fts_title "
        "ON TABLE context_records FIELDS title SEARCH ANALYZER ecb_en BM25;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_context_fts_content "
        "ON TABLE context_records FIELDS content SEARCH ANALYZER ecb_en BM25;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_context_fts_key "
        "ON TABLE context_records FIELDS key SEARCH ANALYZER ecb_en BM25;"
    ),
    # 6. handoffs
    "DEFINE TABLE IF NOT EXISTS handoffs SCHEMALESS;",
    "DEFINE INDEX IF NOT EXISTS ix_handoffs_project_id ON TABLE handoffs FIELDS project_id;",
    "DEFINE INDEX IF NOT EXISTS ix_handoffs_status ON TABLE handoffs FIELDS status;",
    # 7. implementation_reports
    "DEFINE TABLE IF NOT EXISTS implementation_reports SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_reports_project_id "
        "ON TABLE implementation_reports FIELDS project_id;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_reports_commit_sha "
        "ON TABLE implementation_reports FIELDS commit_sha;"
    ),
    # 8. test_runs
    "DEFINE TABLE IF NOT EXISTS test_runs SCHEMALESS;",
    "DEFINE INDEX IF NOT EXISTS ix_test_runs_project_id ON TABLE test_runs FIELDS project_id;",
    "DEFINE INDEX IF NOT EXISTS ix_test_runs_status ON TABLE test_runs FIELDS status;",
    # 9. experiments
    "DEFINE TABLE IF NOT EXISTS experiments SCHEMALESS;",
    "DEFINE INDEX IF NOT EXISTS ix_experiments_project_id ON TABLE experiments FIELDS project_id;",
    # 10. sync_events (outbox)
    "DEFINE TABLE IF NOT EXISTS sync_events SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_sync_events_event_id "
        "ON TABLE sync_events FIELDS event_id UNIQUE;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_sync_events_project_id ON TABLE sync_events FIELDS project_id;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_sync_events_status_retry "
        "ON TABLE sync_events FIELDS status, next_retry_at;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_sync_events_created_at ON TABLE sync_events FIELDS created_at;",
    # 11. sync_inbox (idempotency ledger)
    "DEFINE TABLE IF NOT EXISTS sync_inbox SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_sync_inbox_event_id "
        "ON TABLE sync_inbox FIELDS event_id UNIQUE;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_sync_inbox_project_id ON TABLE sync_inbox FIELDS project_id;",
    # 12. sync_conflicts
    "DEFINE TABLE IF NOT EXISTS sync_conflicts SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_sync_conflicts_project_id "
        "ON TABLE sync_conflicts FIELDS project_id;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_sync_conflicts_status ON TABLE sync_conflicts FIELDS status;",
    # 13. audit_events (append-only)
    "DEFINE TABLE IF NOT EXISTS audit_events SCHEMALESS;",
    "DEFINE INDEX IF NOT EXISTS ix_audit_project_id ON TABLE audit_events FIELDS project_id;",
    "DEFINE INDEX IF NOT EXISTS ix_audit_actor ON TABLE audit_events FIELDS actor_client_id;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_audit_entity "
        "ON TABLE audit_events FIELDS entity_type, entity_id;"
    ),
    "DEFINE INDEX IF NOT EXISTS ix_audit_operation ON TABLE audit_events FIELDS operation;",
    "DEFINE INDEX IF NOT EXISTS ix_audit_created_at ON TABLE audit_events FIELDS created_at;",
    # 14. client_credentials
    "DEFINE TABLE IF NOT EXISTS client_credentials SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_credentials_client_id "
        "ON TABLE client_credentials FIELDS client_id UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS uq_credentials_key_hash "
        "ON TABLE client_credentials FIELDS key_hash UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_credentials_is_revoked "
        "ON TABLE client_credentials FIELDS is_revoked;"
    ),
    # 15. project_memberships
    "DEFINE TABLE IF NOT EXISTS project_memberships SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_membership_project_client "
        "ON TABLE project_memberships FIELDS project_id, client_id UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_memberships_project_id "
        "ON TABLE project_memberships FIELDS project_id;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_memberships_client_id "
        "ON TABLE project_memberships FIELDS client_id;"
    ),
    # 16. mcp_connection_profiles (M8 universal endpoint generator metadata — no plaintext keys)
    "DEFINE TABLE IF NOT EXISTS mcp_connection_profiles SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_conn_profiles_platform "
        "ON TABLE mcp_connection_profiles FIELDS platform_id;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_conn_profiles_client "
        "ON TABLE mcp_connection_profiles FIELDS client_id;"
    ),
    # 17. tunnel_sessions (Continuous Bidirectional Tunnel V0.1)
    "DEFINE TABLE IF NOT EXISTS tunnel_sessions SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_sessions_project "
        "ON TABLE tunnel_sessions FIELDS project_id;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_sessions_client "
        "ON TABLE tunnel_sessions FIELDS client_id;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_sessions_status_expires "
        "ON TABLE tunnel_sessions FIELDS session_status, expires_at;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_sessions_pair_hash "
        "ON TABLE tunnel_sessions FIELDS pair_hash;"
    ),
    # 18. tunnel_counters (atomic monotonic sequence counters per project_id)
    "DEFINE TABLE IF NOT EXISTS tunnel_counters SCHEMALESS;",
    # 19. tunnel_messages (durable ordered message queue)
    "DEFINE TABLE IF NOT EXISTS tunnel_messages SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_tunnel_msg_project_seq "
        "ON TABLE tunnel_messages FIELDS project_id, sequence_number UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS uq_tunnel_msg_idempotency "
        "ON TABLE tunnel_messages FIELDS project_id, sender_id, idempotency_key UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_msg_project_recipient_status "
        "ON TABLE tunnel_messages FIELDS project_id, recipient_id, delivery_status;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_msg_session_seq "
        "ON TABLE tunnel_messages FIELDS session_id, sequence_number;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_msg_expires_at "
        "ON TABLE tunnel_messages FIELDS expires_at;"
    ),
    # 20. tunnel_acknowledgements (idempotent recipient ACKs)
    "DEFINE TABLE IF NOT EXISTS tunnel_acknowledgements SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_tunnel_ack_msg_client "
        "ON TABLE tunnel_acknowledgements FIELDS message_id, client_id UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_ack_project_client "
        "ON TABLE tunnel_acknowledgements FIELDS project_id, client_id;"
    ),
    # 21. tunnel_delivery_attempts (audit trail of delivery/retry attempts)
    "DEFINE TABLE IF NOT EXISTS tunnel_delivery_attempts SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_tunnel_attempts_msg "
        "ON TABLE tunnel_delivery_attempts FIELDS message_id;"
    ),
    # 22. agent_identities (project-scoped agent registry, distinct from sessions)
    "DEFINE TABLE IF NOT EXISTS agent_identities SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_agent_identities_project_agent "
        "ON TABLE agent_identities FIELDS project_id, agent_id UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_agent_identities_project_client "
        "ON TABLE agent_identities FIELDS project_id, client_id;"
    ),
    # 23. agent_progress (latest durable self-reported status per project agent)
    "DEFINE TABLE IF NOT EXISTS agent_progress SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_agent_progress_project_agent "
        "ON TABLE agent_progress FIELDS project_id, agent_id UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_agent_progress_project_status "
        "ON TABLE agent_progress FIELDS project_id, status;"
    ),
    # 24. awareness_events (durable outbox + ordered replayable event log)
    "DEFINE TABLE IF NOT EXISTS awareness_events SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_awareness_events_project_seq "
        "ON TABLE awareness_events FIELDS project_id, sequence_number UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS uq_awareness_events_idempotency "
        "ON TABLE awareness_events FIELDS project_id, actor_client_id, idempotency_key UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_awareness_events_relayed "
        "ON TABLE awareness_events FIELDS project_id, relayed_to_redis;"
    ),
    # 25. awareness_findings (append-only attributed findings; preserves conflicts)
    "DEFINE TABLE IF NOT EXISTS awareness_findings SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS ix_awareness_findings_project_topic "
        "ON TABLE awareness_findings FIELDS project_id, topic;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_awareness_findings_project_created "
        "ON TABLE awareness_findings FIELDS project_id, created_at;"
    ),
    # 26. shared_context_state (durable mirror of Redis pinned state + rolling summary)
    "DEFINE TABLE IF NOT EXISTS shared_context_state SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_shared_ctx_state_project "
        "ON TABLE shared_context_state FIELDS project_id UNIQUE;"
    ),
    # 27. shared_context_turns (append-only durable archive for hot Redis ring rebuild)
    "DEFINE TABLE IF NOT EXISTS shared_context_turns SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_shared_ctx_turns_project_seq "
        "ON TABLE shared_context_turns FIELDS project_id, turn_seq UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS uq_shared_ctx_turns_idempotency "
        "ON TABLE shared_context_turns FIELDS project_id, actor_client_id, idempotency_key UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_shared_ctx_turns_chat_seq "
        "ON TABLE shared_context_turns FIELDS project_id, chat_id, turn_seq;"
    ),
    # 28. web_chats (persistent chat_id hash sessions across web agents until explicitly deleted)
    "DEFINE TABLE IF NOT EXISTS web_chats SCHEMALESS;",
    (
        "DEFINE INDEX IF NOT EXISTS uq_web_chats_chat_id "
        "ON TABLE web_chats FIELDS chat_id UNIQUE;"
    ),
    (
        "DEFINE INDEX IF NOT EXISTS ix_web_chats_project_status "
        "ON TABLE web_chats FIELDS project_id, status;"
    ),
)


def apply_surrealdb_schema(db: SurrealDatabase) -> None:
    """Apply all ECB tables, unique constraints, indexes, and FTS analyzers idempotently."""
    # DDL statements are idempotent via IF NOT EXISTS / OVERWRITE.
    for stmt in SCHEMA_STATEMENTS:
        db.query_checked(stmt)
