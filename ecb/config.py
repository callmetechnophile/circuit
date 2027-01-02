"""Application configuration loaded from environment variables (local SurrealDB only)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for local-first ECB backed solely by persistent SurrealDB."""

    model_config = SettingsConfigDict(
        env_prefix="ECB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Local persistent SurrealDB configuration (sole authoritative database)
    surrealdb_url: str = "ws://127.0.0.1:8010/rpc"
    surrealdb_namespace: str = "ecb"
    surrealdb_database: str = "ecb"
    surrealdb_username: str = "ecb_local"
    surrealdb_password: str = ""
    surrealdb_data_dir: str = ".ecb/surreal_data"
    surrealdb_container_name: str = "ecb-surreal-local"
    surrealdb_volume_name: str = "ecb-surreal-local-vol"
    surrealdb_auto_start: bool = False

    # Encrypted backup & Google Drive disaster recovery
    backup_key_file: str = str(Path.home() / ".ecb" / "backup.key")
    backup_key_b64: str = ""
    backup_backend: Literal["local", "gdrive"] = "gdrive"
    backup_local_dir: str = ".ecb/backups"
    backup_gdrive_folder: str = "ECB-Backups"
    backup_gdrive_folder_id: str = ""
    backup_keep_last_n: int = Field(default=7, ge=1)
    backup_keep_daily: int = Field(default=7, ge=0)
    backup_keep_weekly: int = Field(default=4, ge=0)

    log_level: str = "INFO"
    log_json: bool = True

    auth_enabled: bool = True
    local_client_id: str = "local-dev-client"
    client_api_key: str = ""
    request_max_bytes: int = Field(default=1_048_576, ge=1024)
    rate_limit_per_minute: int = Field(default=120, ge=1)

    github_token: str = ""
    github_repo: str = ""
    github_default_branch: str = "main"
    github_allow_push: bool = False
    github_allow_pr: bool = False

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    allowed_hosts: str = "127.0.0.1,localhost"
    mcp_path: str = "/mcp"
    mcp_stateless_http: bool = True

    # OpenAI Secure MCP Tunnel client helper settings (secrets stay in env outside Git)
    tunnel_client_bin: str = "tunnel-client"
    tunnel_id: str = ""
    tunnel_profile: str = "ecb-local"
    tunnel_health_url: str = "http://127.0.0.1:8090"

    # Optional real public HTTPS base URL (e.g., reverse proxy / Cloudflare Tunnel)
    # Leave blank until actually provisioned; M8 never fabricates placeholder domains.
    public_mcp_base_url: str = ""

    # Continuous Bidirectional Tunnel V0.1 limits & retention
    tunnel_session_ttl_seconds: int = Field(default=3600, ge=30)
    tunnel_heartbeat_timeout_seconds: int = Field(default=120, ge=5)
    tunnel_message_ttl_seconds: int = Field(default=86400, ge=10)
    tunnel_max_payload_bytes: int = Field(default=65536, ge=256)
    tunnel_max_retries: int = Field(default=5, ge=1)
    tunnel_max_wait_seconds: int = Field(default=30, ge=1, le=120)
    tunnel_max_queue_depth: int = Field(default=1000, ge=1)

    # Multi-Agent Awareness Layer V0.1 (DRAFT spec; Redis loopback-only coordination)
    redis_enabled: bool = True
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_socket_timeout_seconds: float = Field(default=1.0, gt=0.0, le=10.0)
    awareness_presence_ttl_seconds: int = Field(default=90, ge=5, le=3600)
    awareness_lease_ttl_seconds: int = Field(default=60, ge=5, le=3600)
    awareness_stream_maxlen: int = Field(default=10000, ge=100, le=1_000_000)
    awareness_max_payload_bytes: int = Field(default=16384, ge=256, le=65536)
    awareness_event_retention_days: int = Field(default=30, ge=1, le=365)
    awareness_context_max_tokens: int = Field(default=1500, ge=128, le=32000)
    awareness_context_keep_last_n: int = Field(default=12, ge=1, le=200)
    awareness_context_max_summary_chars: int = Field(default=4000, ge=256, le=32000)
    github_freshness_max_age_seconds: int = Field(default=300, ge=10, le=86400)

    # Dedicated Cuprum MCP Bridge (fail-closed; execution stays inside Cuprum)
    cuprum_enabled: bool = True
    cuprum_mcp_bin: str = "cuprum_mcp"
    cuprum_mcp_db_path: str = ""
    cuprum_mcp_cluster_id: str = ""
    cuprum_mcp_client_id: str = ""
    cuprum_mcp_registry_path: str = ""
    cuprum_mcp_mock_openpbs: bool = False
    cuprum_wsl_distro: str = ""
    cuprum_metrics_url: str = "http://127.0.0.1:9108/metrics"
    cuprum_admin_url: str = "http://127.0.0.1:8444/api/admin/requests"
    cuprum_admin_token: str = ""
    cuprum_admin_token_file: str = ""
    cuprum_nats_url: str = "nats://127.0.0.1:4222"
    cuprum_nats_enabled: bool = False
    cuprum_timeout_seconds: float = Field(default=20.0, gt=0.0, le=300.0)
    cuprum_max_output_bytes: int = Field(default=16384, ge=512, le=65536)
    cuprum_sim_cache_ttl_seconds: int = Field(default=86400 * 7, ge=60)
    cuprum_tool_cache_ttl_seconds: int = Field(default=300, ge=10)
    cuprum_lease_ttl_seconds: int = Field(default=300, ge=10, le=3600)
    cuprum_admin_cache_ttl_seconds: int = Field(default=3600, ge=30)

    # Dedicated Skill Router × SurrealDB MoE MCP Bridge (zero skill catalogue duplication)
    skill_router_enabled: bool = True
    skill_router_bin: str = "D:/Projects/skills/target/debug/skill-router.exe"
    skill_router_root_dir: str = "D:/Projects/skills"
    skill_router_surreal_db: str = ""
    skill_router_index_path: str = "D:/Projects/skills/registry/skill-index.json"
    skill_router_archive_dir: str = "D:/Packages/skill-archive/gemini-config-skills"
    skill_router_timeout_seconds: float = Field(default=20.0, gt=0.0, le=300.0)
    skill_router_cache_ttl_seconds: float = Field(default=300.0, gt=0.0, le=86400.0)

    @property
    def allowed_hosts_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]

    @property
    def normalized_mcp_path(self) -> str:
        raw = self.mcp_path.strip() or "/mcp"
        return raw if raw.startswith("/") else f"/{raw}"
