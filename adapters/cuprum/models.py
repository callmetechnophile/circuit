"""Typed models, redaction/bounding helpers, and deterministic cache keys for Cuprum MCP."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from pydantic import BaseModel, Field

from ecb.awareness.models import redact_secrets

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$")
_SHA256_DIGEST_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")

READ_ONLY_CUPRUM_TOOLS: frozenset[str] = frozenset(
    {
        "list_clusters",
        "list_nodes",
        "get_node_resources",
        "get_cluster_capacity",
        "list_queues",
        "list_jobs",
        "get_job_status",
        "get_job_allocation",
        "get_resource_utilization",
        "search_engineering_tools",
        "get_execution_provenance",
    }
)
MUTATION_CUPRUM_TOOLS: frozenset[str] = frozenset({"submit_workload", "cancel_workload"})
ALLOWED_CUPRUM_TOOLS: frozenset[str] = READ_ONLY_CUPRUM_TOOLS | MUTATION_CUPRUM_TOOLS


def validate_safe_id(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned or not _ID_RE.match(cleaned):
        raise ValueError(f"Invalid {field_name}: '{value}'.")
    return cleaned


def compute_sim_cache_key(
    *,
    tool_id: str,
    tool_version: str = "",
    image_digest: str,
    inputs: dict[str, Any] | None = None,
    flags: dict[str, Any] | None = None,
) -> str:
    """Compute deterministic SHA-256 cache key for a Cuprum simulation run."""
    canonical = {
        "flags": flags or {},
        "image_digest": image_digest.strip().lower(),
        "inputs": inputs or {},
        "tool_id": tool_id.strip().lower(),
        "tool_version": tool_version.strip(),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(blob).hexdigest()


def bound_and_redact(value: Any, max_bytes: int = 16384) -> Any:
    """Recursively redact secrets and truncate serialized payloads to `max_bytes` UTF-8."""
    redacted = redact_secrets(value)
    raw = json.dumps(redacted, default=str, ensure_ascii=False)
    encoded = raw.encode("utf-8")
    if len(encoded) <= max_bytes:
        return redacted
    # Bound cleanly while preserving structured JSON envelope
    keep = max(256, max_bytes - 160)
    snippet = encoded[:keep].decode("utf-8", errors="ignore")
    return {
        "truncated": True,
        "original_bytes": len(encoded),
        "max_bytes": max_bytes,
        "preview": snippet,
    }


def degraded_response(
    component: str, reason: str, *, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Fail-closed structured response when Cuprum MCP / Controller / Bus is unreachable."""
    out: dict[str, Any] = {
        "available": False,
        "status": "DEGRADED_UNAVAILABLE",
        "component": component,
        "reason": str(redact_secrets(reason))[:400],
    }
    if details:
        out["details"] = bound_and_redact(details, max_bytes=2048)
    return out


def validate_image_digest(image_digest: str) -> str:
    cleaned = image_digest.strip()
    if not _SHA256_DIGEST_RE.match(cleaned):
        raise ValueError(
            "image_digest must be a pinned 'sha256:<64 hex>' digest."
        )
    return cleaned.lower()


class WorkloadResources(BaseModel):
    cpu_cores: int = Field(..., ge=1, le=1024)
    memory_bytes: int = Field(..., ge=1_048_576)
    gpu_count: int = Field(default=0, ge=0, le=64)
    walltime_seconds: int = Field(default=300, ge=1, le=86400)


class DagStep(BaseModel):
    step_id: str = Field(..., min_length=1, max_length=64)
    tool_id: str = Field(..., min_length=1, max_length=64)
    tool_version: str = Field(default="")
    image_digest: str = Field(default="")
    inputs: dict[str, Any] = Field(default_factory=dict)
    flags: dict[str, Any] = Field(default_factory=dict)
    resources: WorkloadResources | None = None
    cluster_id: str = Field(default="")
    approval_id: str = Field(default="")
    idempotency_key: str = Field(default="")
    depends_on: list[str] = Field(default_factory=list)
    walltime_seconds: int = Field(default=300, ge=1, le=86400)
    action: str = Field(default="submit_workload")
