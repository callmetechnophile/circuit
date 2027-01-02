# Connecting Skill Router × CIRCUIT via Tailscale (ChatGPT & Gemini Web)

## Active Tailscale Topology

- **Tailscale Host:** `tech-kart` (`100.99.67.66`)
- **Active Funnel URL:** `https://tech-kart.taild9bffe.ts.net` → `http://127.0.0.1:8050`
- **Streamable HTTP MCP Endpoint:** **`https://tech-kart.taild9bffe.ts.net/mcp`**

## Start the Gateway

```powershell
powershell -ExecutionPolicy Bypass -File D:\Projects\circuit\scripts\start-tailscale-gateway.ps1
```

This exposes all **101 CIRCUIT MCP tools** (including all **10 universal Skill Router tools** backed by SurrealDB, with automatic fallback to `D:\Projects\skills\registry\skill-index.json` when the exclusive `SurrealKv` lock is held by Antigravity's local MCP session).

## ChatGPT & Gemini Web Setup

1. Ensure Tailscale Funnel is active: `tailscale serve status` (proxies `https://tech-kart.taild9bffe.ts.net` → `http://127.0.0.1:8050`).
2. Add a remote MCP connector in **ChatGPT** or **Gemini Web** pointing to:
   - **MCP Server URL:** `https://tech-kart.taild9bffe.ts.net/mcp`
   - **Auth:** Bearer API key / CIRCUIT M8 OAuth configured on the server.
3. Because CIRCUIT's MCP `initialize` `instructions` include rule `(10) AUTOMATIC SKILL ROUTER`, ChatGPT and Gemini Web **automatically**:
   - Call `route_task(requirement=...)` or `search_skills(query=...)` whenever a task needs specialized expertise.
   - Consult the canonical `3,333`-skill index (`registry/skill-index.json` / SurrealDB) without installing thousands of skills.
   - Call `load_skill(skill_id=...)` on demand for selected experts only.
   - Use `resolve_skill_dependencies` and `execute_skill` for safe multi-expert handoff.
