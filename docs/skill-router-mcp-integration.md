# Skill Router × CIRCUIT — Universal MCP Integration Guide

## Architecture

- **Layer A — CIRCUIT MCP (`apps/mcp/server.py`):** Universal MCP gateway (stdio + Streamable HTTP), `CallerContext` auth, project isolation, input validation, rate/size caps, audit logging, and version-aware TTL caching.
- **Layer B — Skill Router Runtime (`D:\Projects\skills`):** MoE routing (`R(s) = w1*Intent + w2*Context + w3*Domain + w4*Capability + w5*Availability`), dynamic Top-K, static trust scanning, SHA-256 verification, and stdio MCP backend (`skill-router mcp`).
- **Layer C — Local SurrealDB (`SurrealKv`):** Single authoritative store of all `3,333` skills, untruncated `SKILL.md` files, indexes, versions, dependencies, sources, and routing events.

Zero skill catalogue duplication exists inside CIRCUIT or connected AI clients.

## 10 Universal Skill MCP Tools

1. `search_skills` — Stage A compact metadata search.
2. `get_skill` — Single skill metadata, version, deps, source, checksum.
3. `load_skill` — Stage B full canonical instructions (`version`, `section_selector`, `max_tokens`).
4. `route_task` — Hybrid MoE routing engine returning selected experts, rationale, and plan.
5. `resolve_skill_dependencies` — Topological order, missing deps, and cycle detection.
6. `list_skills` — Paginated compact summaries (`cursor`, `limit`, `domain`, `status`).
7. `execute_skill` — Validated safe execution handoff (strictly distinct from loading; no arbitrary code execution).
8. `get_skill_version` — Version, checksum, status, and timestamps.
9. `get_routing_history` — Prior routing events and token savings (project-scoped).
10. `refresh_skill_registry` — Admin/maintainer-only sync & cache invalidation.

## Environment Variables (`ECB_`)

```env
ECB_SKILL_ROUTER_ENABLED=true
ECB_SKILL_ROUTER_BIN=D:/Projects/skills/target/debug/skill-router.exe
ECB_SKILL_ROUTER_ROOT_DIR=D:/Projects/skills
ECB_SKILL_ROUTER_SURREAL_DB=
ECB_SKILL_ROUTER_TIMEOUT_SECONDS=20
ECB_SKILL_ROUTER_CACHE_TTL_SECONDS=300
```

## Cross-Platform Client Configuration

### Antigravity / Claude Desktop / Cursor / VS Code (stdio)

```json
{
  "mcpServers": {
    "circuit": {
      "command": "D:/mcp-connector/.venv/Scripts/python.exe",
      "args": ["-m", "apps.mcp.main", "--transport", "stdio"],
      "env": { "PYTHONPATH": "D:/Projects/circuit" }
    }
  }
}
```

### ChatGPT / Remote MCP Clients (Streamable HTTP)

Run CIRCUIT with `--transport streamable-http` behind an authenticated HTTPS reverse proxy or OpenAI Secure MCP Tunnel. Point the client at `https://<your-host>/mcp` with Bearer/OAuth credentials configured in CIRCUIT M8.

## Security & Recovery

- Every tool runs through CIRCUIT's `_execute_tool` with `CallerContext`, project-isolation checks (`require_project_access`), and structured audit logs.
- `refresh_skill_registry` requires `admin` or `maintainer` role.
- Traversal (`..`, `/`, `\`), empty queries, invalid cursors, and oversized limits are rejected with `VALIDATION_ERROR`.
- Broken pipes / subprocess crashes trigger automatic reconnect inside `SkillRouterMcpClient`.
- Backups live in SurrealDB (`skill-router db backup --output <path>`).
