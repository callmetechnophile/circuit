"""Unit tests for CIRCUIT SkillRouterBridgeService (all 10 tools, auth, cache, concurrency)."""

from __future__ import annotations

import concurrent.futures
from typing import Any

import pytest

from adapters.skill_router.client import SkillRouterMcpError
from adapters.skill_router.service import SkillRouterBridgeService
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import (
    AuthorizationError,
    DomainError,
    NotFoundError,
    ValidationDomainError,
)
from ecb.security.context import CallerContext


class FakeSkillRouterClient:
    """In-memory fake backing SkillRouterBridgeService for deterministic unit tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.disconnected = False
        self.skills: dict[str, dict[str, Any]] = {
            "security-audit": {
                "skill": {
                    "skill_id": "security-audit",
                    "name": "security-audit",
                    "description": "Audit JWT and XSS vulnerabilities",
                    "version": "1.2.0",
                    "status": "active",
                    "source_id": "gemini-archive",
                    "checksum": "abc123",
                    "created_at": "2027-01-01T00:00:00Z",
                    "updated_at": "2027-01-02T00:00:00Z",
                },
                "index": {
                    "skill_id": "security-audit",
                    "domains": ["security"],
                    "capabilities": ["jwt audit", "xss review"],
                    "execution_mode": "instruction",
                },
                "content": (
                    "# Security Audit\n"
                    "## Auth Review\nCheck JWT signature verification.\n"
                    "## Injection Checks\nVerify parameterized SQL.\n"
                ),
                "deps": ["sql-tuning"],
            },
            "sql-tuning": {
                "skill": {
                    "skill_id": "sql-tuning",
                    "name": "sql-tuning",
                    "description": "Optimize SQL queries and indexes",
                    "version": "1.0.0",
                    "status": "active",
                    "source_id": "gemini-archive",
                    "checksum": "def456",
                    "created_at": "2027-01-01T00:00:00Z",
                    "updated_at": "2027-01-01T00:00:00Z",
                },
                "index": {
                    "skill_id": "sql-tuning",
                    "domains": ["database"],
                    "capabilities": ["indexing"],
                    "execution_mode": "instruction",
                },
                "content": "# SQL Tuning\n## Indexing\nUse EXPLAIN ANALYZE.\n",
                "deps": [],
            },
            "cycle-a": {
                "skill": {
                    "skill_id": "cycle-a",
                    "version": "1.0.0",
                    "status": "active",
                    "checksum": "1",
                    "source_id": "s",
                },
                "index": {"domains": ["planning"], "execution_mode": "instruction"},
                "content": "# A\n",
                "deps": ["cycle-b"],
            },
            "cycle-b": {
                "skill": {
                    "skill_id": "cycle-b",
                    "version": "1.0.0",
                    "status": "active",
                    "checksum": "2",
                    "source_id": "s",
                },
                "index": {"domains": ["planning"], "execution_mode": "instruction"},
                "content": "# B\n",
                "deps": ["cycle-a"],
            },
        }
        self.history: list[dict[str, Any]] = []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        if self.disconnected:
            raise SkillRouterMcpError("disconnected", code="SKILL_ROUTER_DISCONNECTED")
        if name == "search_skills":
            q = arguments["query"].lower()
            out = []
            for sid, data in self.skills.items():
                if q in sid or q in data["skill"].get("description", "").lower():
                    out.append({"skill_id": sid, "name": sid, "score": 0.9})
            return out[: arguments.get("limit", 10)]
        if name == "get_skill":
            sid = arguments["skill_id"]
            if sid not in self.skills:
                return {"skill": None, "index": None}
            return {"skill": self.skills[sid]["skill"], "index": self.skills[sid]["index"]}
        if name == "load_skill":
            sid = arguments["skill_id"]
            if sid not in self.skills:
                raise SkillRouterMcpError(f"Skill not found: {sid}", code="NOT_FOUND")
            d = self.skills[sid]
            return {
                "skill": d["skill"],
                "index": d["index"],
                "file": {"content": d["content"], "checksum": d["skill"]["checksum"]},
                "loaded_content": d["content"],
                "checksum_verified": True,
                "trust_status": "APPROVED",
                "est_tokens": len(d["content"]) // 4,
            }
        if name == "route_task":
            evt = {
                "event_id": "evt-1",
                "query": arguments["query"],
                "workflow_mode": "single-expert",
                "selected_experts": [{"summary": {"skill_id": "security-audit"}}],
            }
            self.history.append(evt)
            return evt
        if name == "resolve_dependencies":
            sid = arguments["skill_id"]
            return {"skill_id": sid, "dependencies": self.skills.get(sid, {}).get("deps", [])}
        if name == "list_skills":
            off = arguments.get("offset", 0)
            lim = arguments.get("limit", 25)
            items = [{"skill_id": sid} for sid in sorted(self.skills.keys())]
            return {"offset": off, "limit": lim, "items": items[off : off + lim]}
        if name == "execute_skill":
            return {
                "skill_id": arguments["skill_id"],
                "execution_status": "handoff_ready",
                "output": "ok",
            }
        if name == "get_routing_history":
            return self.history[: arguments.get("limit", 20)]
        if name == "refresh_registry":
            return {"ingested_new": 0, "unchanged": len(self.skills)}
        raise SkillRouterMcpError(f"unknown tool {name}")

    def health_check(self) -> bool:
        return not self.disconnected

    def close(self) -> None:
        pass


def _make_service() -> tuple[SkillRouterBridgeService, FakeSkillRouterClient]:
    fake = FakeSkillRouterClient()
    settings = Settings(skill_router_enabled=True, skill_router_cache_ttl_seconds=60.0)
    return SkillRouterBridgeService(settings, client=fake), fake  # type: ignore[arg-type]


def _agent(
    client_id: str = "client-a", projects: frozenset[str] = frozenset({"proj-1"})
) -> CallerContext:
    return CallerContext(
        client_id=client_id, roles=frozenset({Role.AGENT}), allowed_project_ids=projects
    )


def _admin() -> CallerContext:
    return CallerContext(client_id="admin", roles=frozenset({Role.ADMIN}), is_admin=True)


def test_all_ten_tools_and_cross_client_sharing() -> None:
    svc, fake = _make_service()
    client_a = _agent("chatgpt-client")
    client_b = _agent("claude-client")

    # 1. search_skills (client A)
    s = svc.search_skills(client_a, query="security", project_id="proj-1")
    assert s["count"] == 1
    assert s["skills"][0]["skill_id"] == "security-audit"

    # 2. get_skill (client B hits cache populated by client A!)
    m1 = svc.get_skill(client_a, skill_id="security-audit", project_id="proj-1")
    m2 = svc.get_skill(client_b, skill_id="security-audit", project_id="proj-1")
    assert m1 == m2
    assert sum(1 for n, _ in fake.calls if n == "get_skill") == 1

    # 3. load_skill with section_selector & version verification
    loaded = svc.load_skill(
        client_b,
        skill_id="security-audit",
        version="1.2.0",
        section_selector="Auth Review",
        project_id="proj-1",
    )
    assert loaded["section_matched"] is True
    assert "JWT signature" in loaded["loaded_content"]
    assert "SQL" not in loaded["loaded_content"]

    with pytest.raises(NotFoundError):
        svc.load_skill(client_a, skill_id="security-audit", version="9.9.9")

    # 4. route_task
    r = svc.route_task(client_a, requirement="audit jwt", project_id="proj-1")
    assert r["gateway"] == "circuit-mcp"
    assert r["selected_experts"][0]["summary"]["skill_id"] == "security-audit"

    # 5. resolve_skill_dependencies (normal + cycle detection)
    deps = svc.resolve_skill_dependencies(client_a, skill_ids=["security-audit"])
    assert deps["execution_order"] == ["sql-tuning", "security-audit"]
    assert deps["missing_dependencies"] == []
    cyc = svc.resolve_skill_dependencies(client_a, skill_ids=["cycle-a"])
    assert cyc["circular_dependencies"]

    # 6. list_skills pagination
    page1 = svc.list_skills(client_a, cursor="0", limit=2)
    assert page1["count"] == 2
    assert page1["next_cursor"] == "2"

    # 7. execute_skill
    ex = svc.execute_skill(client_b, skill_id="security-audit", task="review login")
    assert ex["execution_status"] == "handoff_ready"
    assert ex["caller_client_id"] == "claude-client"

    # 8. get_skill_version
    ver = svc.get_skill_version(client_a, skill_id="security-audit")
    assert ver["current_version"] == "1.2.0"

    # 9. get_routing_history
    hist = svc.get_routing_history(client_b, limit=5)
    assert hist["count"] == 1

    # 10. refresh_skill_registry invalidates cache & enforces RBAC
    with pytest.raises(AuthorizationError):
        svc.refresh_skill_registry(client_a)
    before_refresh = sum(
        1 for n, a in fake.calls if n == "get_skill" and a.get("skill_id") == "security-audit"
    )
    svc.refresh_skill_registry(_admin())
    svc.get_skill(_admin(), skill_id="security-audit")
    after_refresh = sum(
        1 for n, a in fake.calls if n == "get_skill" and a.get("skill_id") == "security-audit"
    )
    assert after_refresh == before_refresh + 1


def test_security_validation_and_disconnection() -> None:
    svc, fake = _make_service()
    agent = _agent(projects=frozenset({"proj-1"}))

    # Project isolation
    with pytest.raises(AuthorizationError):
        svc.search_skills(agent, query="security", project_id="proj-secret")

    # Input validation
    with pytest.raises(ValidationDomainError):
        svc.get_skill(agent, skill_id="../etc/passwd")
    with pytest.raises(ValidationDomainError):
        svc.search_skills(agent, query="   ")
    with pytest.raises(ValidationDomainError):
        svc.list_skills(agent, cursor="not-an-int")

    # Disconnection error propagation
    fake.disconnected = True
    assert svc.health_check() is False
    with pytest.raises(DomainError) as exc_info:
        svc.search_skills(agent, query="security")
    assert exc_info.value.code == "SKILL_ROUTER_DISCONNECTED"


def test_concurrent_requests() -> None:
    svc, _ = _make_service()
    agent = _agent()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(svc.search_skills, agent, query="security") for _ in range(20)]
        results = [f.result() for f in futs]
    assert all(r["count"] == 1 for r in results)


def test_activate_skills_single_and_router_modes() -> None:
    svc, _ = _make_service()
    agent = _agent()

    # Specific skill mode: `circuit --skills --activate "security-audit"`
    single = svc.activate_skills(agent, skill_name='"security-audit"')
    assert single["mode"] == "single-skill-activated"
    assert single["active_skills"] == ["security-audit"]
    assert single["skill_payload"]["skill"]["skill_id"] == "security-audit"

    # Default router mode: `circuit --skills --activate`
    router = svc.activate_skills(agent, conversation_context="audit jwt vulnerabilities")
    assert router["mode"] == "router-activated"
    assert "routing_preview" in router
    assert (
        router["routing_preview"]["selected_experts"][0]["summary"]["skill_id"] == "security-audit"
    )
