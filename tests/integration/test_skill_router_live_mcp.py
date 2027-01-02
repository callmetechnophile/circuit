"""Live E2E integration test verifying CIRCUIT x Skill Router x SurrealDB.

If the primary DB at `D:/Projects/skills/.skill-router/surrealdb` is currently
held by another live `skill-router mcp` process (exclusive SurrealKv lock),
this test automatically initializes and ingests a temporary SurrealKv registry
using the real `skill-router.exe` binary so the complete live stdio MCP gateway
path is always exercised without lock contention.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from adapters.skill_router import SkillRouterBridgeService
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.security.context import CallerContext

SKILL_ROUTER_BIN = "D:/Projects/skills/target/debug/skill-router.exe"


def _seed_temp_registry(tmp_path: Path) -> tuple[str, str]:
    skills_dir = tmp_path / "skills"
    (skills_dir / "kubernetes-ops").mkdir(parents=True)
    (skills_dir / "kubernetes-ops" / "SKILL.md").write_text(
        "---\nname: kubernetes-ops\n"
        "description: Deploy hardened Kubernetes workloads with Helm\n---\n"
        "# Kubernetes Ops\n## Deploy\nUse non-root containers.\n",
        encoding="utf-8",
    )
    (skills_dir / "security-audit").mkdir(parents=True)
    (skills_dir / "security-audit" / "SKILL.md").write_text(
        "---\nname: security-audit\ndescription: Audit JWT authentication and SQL injection risks\n"
        "dependencies:\n  - kubernetes-ops\n---\n"
        "# Security Audit\n## Auth Review\nVerify JWT signatures.\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "surrealdb"
    res = subprocess.run(
        [
            SKILL_ROUTER_BIN,
            "--root",
            str(tmp_path),
            "skills",
            "ingest",
            "--db",
            str(db_path),
            "--source-id",
            "live-e2e",
            "--dir",
            str(skills_dir),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert '"ingested_new": 2' in res.stdout
    return str(tmp_path), str(db_path)


@pytest.mark.skipif(
    not os.path.exists(SKILL_ROUTER_BIN),
    reason="skill-router binary not built",
)
def test_live_circuit_to_skill_router_cross_client(tmp_path: Path) -> None:
    # Try primary DB first; fall back to isolated temp SurrealKv if locked by host MCP
    primary_settings = Settings(
        skill_router_enabled=True,
        skill_router_bin=SKILL_ROUTER_BIN,
        skill_router_root_dir="D:/Projects/skills",
        skill_router_timeout_seconds=15.0,
    )
    svc = SkillRouterBridgeService(primary_settings)
    using_primary = svc.health_check()
    if not using_primary:
        svc.close()
        root_dir, db_path = _seed_temp_registry(tmp_path)
        svc = SkillRouterBridgeService(
            Settings(
                skill_router_enabled=True,
                skill_router_bin=SKILL_ROUTER_BIN,
                skill_router_root_dir=root_dir,
                skill_router_surreal_db=db_path,
                skill_router_timeout_seconds=20.0,
            )
        )
        assert svc.health_check() is True

    client_a = CallerContext(client_id="vscode-client", roles=frozenset({Role.AGENT}))
    client_b = CallerContext(client_id="chatgpt-client", roles=frozenset({Role.AGENT}))

    try:
        t0 = time.perf_counter()
        search_res = svc.search_skills(client_a, query="kubernetes", limit=5)
        search_ms = (time.perf_counter() - t0) * 1000.0
        assert search_res["count"] >= 1

        skill_id = search_res["skills"][0]["skill_id"]
        t1 = time.perf_counter()
        loaded = svc.load_skill(client_b, skill_id=skill_id, max_tokens=1500)
        load_ms = (time.perf_counter() - t1) * 1000.0
        assert loaded["checksum_verified"] is True
        assert loaded["skill"]["skill_id"] == skill_id

        t2 = time.perf_counter()
        routed = svc.route_task(
            client_a,
            requirement="audit jwt authentication vulnerabilities",
            max_experts=3,
        )
        route_ms = (time.perf_counter() - t2) * 1000.0
        assert routed["gateway"] == "circuit-mcp"
        assert len(routed["selected_experts"]) >= 1

        page = svc.list_skills(client_b, cursor="0", limit=10)
        assert page["count"] >= 2

        ver = svc.get_skill_version(client_a, skill_id=skill_id)
        assert ver["skill_id"] == skill_id

        hist = svc.get_routing_history(client_b, limit=5)
        assert hist["count"] >= 1

        print(
            f"\nLIVE E2E METRICS (primary_db={using_primary}): "
            f"search={search_ms:.0f}ms load={load_ms:.0f}ms "
            f"route={route_ms:.0f}ms top_skill={skill_id}"
        )
    finally:
        svc.close()
