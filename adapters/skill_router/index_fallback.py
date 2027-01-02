"""Portable read-only fallback index reading `registry/skill-index.json` and disk SKILL.md files.

Used automatically by `SkillRouterBridgeService` when the exclusive `SurrealKv` file lock
is held by another local `skill-router mcp` process (e.g. Antigravity), so remote MCP
clients over Tailscale (ChatGPT, Gemini Web) always have uninterrupted access to the
canonical 3,333-skill index generated from SurrealDB without duplicating the database.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

_DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    "security": (
        "security",
        "pentest",
        "vuln",
        "audit",
        "owasp",
        "xss",
        "sqli",
        "jwt",
        "auth",
        "iam",
    ),
    "frontend": (
        "react",
        "nextjs",
        "vue",
        "svelte",
        "css",
        "tailwind",
        "ui",
        "ux",
        "component",
        "accessibility",
    ),
    "backend": (
        "api",
        "rest",
        "graphql",
        "grpc",
        "rust",
        "backend",
        "server",
        "endpoint",
        "microservice",
    ),
    "database": (
        "sql",
        "postgres",
        "sqlite",
        "surrealdb",
        "database",
        "schema",
        "migration",
        "query",
        "index",
    ),
    "devops": (
        "docker",
        "kubernetes",
        "k8s",
        "helm",
        "terraform",
        "ci",
        "cd",
        "deploy",
        "aws",
        "azure",
        "gcp",
    ),
    "ai-ml": (
        "llm",
        "ai",
        "ml",
        "rag",
        "embedding",
        "onnx",
        "mcp",
        "agent",
        "prompt",
        "router",
        "moe",
    ),
    "testing": (
        "test",
        "tdd",
        "pytest",
        "jest",
        "vitest",
        "playwright",
        "e2e",
        "benchmark",
        "verify",
    ),
    "mobile": ("ios", "android", "swift", "kotlin", "flutter", "expo", "mobile"),
    "seo-marketing": ("seo", "marketing", "copywriting", "cro", "analytics", "keyword"),
    "planning": ("plan", "spec", "architecture", "design", "refactor", "workflow"),
}

_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "your",
        "when",
        "use",
        "using",
        "into",
        "are",
        "was",
        "will",
        "can",
        "all",
        "not",
        "you",
        "how",
        "what",
        "make",
        "need",
        "want",
        "help",
        "please",
        "build",
        "create",
        "add",
        "update",
        "fix",
    }
)


def _tokenize(text: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    for ch in text.lower():
        if ch.isalnum() or ch in ("-", "_"):
            cur.append(ch)
        elif cur:
            tok = "".join(cur)
            if len(tok) >= 2 and tok not in _STOP_WORDS:
                out.append(tok)
            cur.clear()
    if cur:
        tok = "".join(cur)
        if len(tok) >= 2 and tok not in _STOP_WORDS:
            out.append(tok)
    return out


def _detect_domains(text: str) -> list[str]:
    low = text.lower()
    return [dom for dom, kws in _DOMAIN_HINTS.items() if any(k in low for k in kws)]


def _overlap(terms: list[str], haystack: str) -> float:
    if not terms:
        return 0.0
    h = haystack.lower()
    hits = sum(1 for t in terms if t in h)
    return hits / len(terms)


class PortableIndexFallback:
    """Thread-safe mtime-watched reader for `registry/skill-index.json` + skill files."""

    def __init__(self, index_path: str, search_dirs: list[str]) -> None:
        self.index_path = Path(index_path)
        self.search_dirs = [Path(d) for d in search_dirs if d and d.strip()]
        self._lock = threading.Lock()
        self._mtime: float = -1.0
        self._entries: list[dict[str, Any]] = []
        self._by_id: dict[str, dict[str, Any]] = {}
        self._path_cache: dict[str, Path] = {}
        self._history: list[dict[str, Any]] = []

    def available(self) -> bool:
        return self.index_path.is_file()

    def _reload_if_needed(self) -> None:
        if not self.index_path.is_file():
            return
        mtime = os.path.getmtime(self.index_path)
        with self._lock:
            if mtime == self._mtime and self._entries:
                return
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            skills = data.get("skills", [])
            self._entries = skills
            self._by_id = {str(s["id"]): s for s in skills if "id" in s}
            self._mtime = mtime

    def search_skills(
        self, query: str, domain: str | None = None, limit: int = 10
    ) -> list[dict[str, Any]]:
        self._reload_if_needed()
        terms = _tokenize(query)
        scored: list[tuple[float, dict[str, Any]]] = []
        dom_filter = domain.lower() if domain else None
        for entry in self._entries:
            if entry.get("status", "active") != "active":
                continue
            domains = [str(d) for d in entry.get("domains", [])]
            if dom_filter and not any(d.lower() == dom_filter for d in domains):
                continue
            if not terms:
                score = 1.0
            else:
                sid = str(entry.get("id", "")).lower()
                name = str(entry.get("name", "")).lower()
                desc = str(entry.get("description", "")).lower()
                caps = " ".join(entry.get("capabilities", [])).lower()
                kws = " ".join(entry.get("keywords", [])).lower()
                dom_str = " ".join(domains).lower()
                s = 0.0
                hits = 0
                for t in terms:
                    m = False
                    if sid == t or name == t:
                        s += 5.0
                        m = True
                    elif t in sid or t in name:
                        s += 3.0
                        m = True
                    if t in caps:
                        s += 2.0
                        m = True
                    if t in dom_str:
                        s += 1.5
                        m = True
                    if t in kws:
                        s += 1.2
                        m = True
                    if t in desc:
                        s += 1.0
                        m = True
                    if m:
                        hits += 1
                if hits == 0:
                    continue
                score = s * (0.5 + 0.5 * (hits / len(terms)))
            scored.append((score, entry))
        scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("id", ""))))
        return [
            {
                "skill_id": e["id"],
                "name": e.get("name", e["id"]),
                "description": e.get("description", ""),
                "domains": e.get("domains", []),
                "capability_summary": ", ".join(e.get("capabilities", [])[:4]),
                "dependencies": e.get("dependencies", []),
                "version": e.get("version", "1.0.0"),
                "status": e.get("status", "active"),
                "source_id": e.get("source_ref", "registry-index"),
                "score": round(sc, 4),
            }
            for sc, e in scored[:limit]
        ]

    def get_skill(self, skill_id: str) -> dict[str, Any] | None:
        self._reload_if_needed()
        e = self._by_id.get(skill_id)
        if e is None:
            return None
        return {
            "skill": {
                "skill_id": e["id"],
                "name": e.get("name", e["id"]),
                "description": e.get("description", ""),
                "version": e.get("version", "1.0.0"),
                "status": e.get("status", "active"),
                "source_id": e.get("source_ref", "registry-index"),
                "checksum": e.get("checksum", ""),
            },
            "index": {
                "skill_id": e["id"],
                "domains": e.get("domains", []),
                "capabilities": e.get("capabilities", []),
                "keywords": e.get("keywords", []),
                "dependencies": e.get("dependencies", []),
                "execution_mode": "instruction",
            },
            "source_mode": "portable-index",
        }

    def list_skills(
        self, offset: int = 0, limit: int = 25, status: str = "active"
    ) -> dict[str, Any]:
        self._reload_if_needed()
        filtered = [e for e in self._entries if not status or e.get("status", "active") == status]
        page = filtered[offset : offset + limit]
        return {
            "offset": offset,
            "limit": limit,
            "total": len(filtered),
            "items": [
                {
                    "skill_id": e["id"],
                    "name": e.get("name", e["id"]),
                    "description": e.get("description", ""),
                    "domains": e.get("domains", []),
                    "version": e.get("version", "1.0.0"),
                    "status": e.get("status", "active"),
                    "source_id": e.get("source_ref", "registry-index"),
                }
                for e in page
            ],
            "source_mode": "portable-index",
        }

    def _find_skill_file(self, skill_id: str) -> Path | None:
        with self._lock:
            cached = self._path_cache.get(skill_id)
            if cached and cached.is_file():
                return cached
        for root in self.search_dirs:
            direct = root / skill_id / "SKILL.md"
            if direct.is_file():
                with self._lock:
                    self._path_cache[skill_id] = direct
                return direct
            for sub in ("core", "community"):
                nested = root / sub / skill_id / "SKILL.md"
                if nested.is_file():
                    with self._lock:
                        self._path_cache[skill_id] = nested
                    return nested
        return None

    def load_skill(self, skill_id: str, max_tokens: int | None = None) -> dict[str, Any] | None:
        meta = self.get_skill(skill_id)
        if meta is None:
            return None
        path = self._find_skill_file(skill_id)
        if path is None:
            return None
        raw_bytes = path.read_bytes()
        content = raw_bytes.decode("utf-8", errors="replace")
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        expected_sha = meta["skill"].get("checksum", "")
        loaded = content
        truncated = False
        if max_tokens is not None and (len(content) + 3) // 4 > max_tokens:
            max_bytes = max(256, max_tokens * 4)
            loaded = (
                content[:max_bytes]
                + "\n\n[... content capped to budget; full file preserved on disk ...]\n"
            )
            truncated = True
        headings = [ln.strip() for ln in content.splitlines() if ln.strip().startswith("#")]
        return {
            "skill": meta["skill"],
            "index": meta["index"],
            "file": {"content": content, "checksum": expected_sha, "source_path": str(path)},
            "loaded_content": loaded,
            "checksum_verified": bool(not expected_sha or actual_sha == expected_sha),
            "trust_status": "PORTABLE_INDEX",
            "truncated_to_budget": truncated,
            "section_headings": headings,
            "est_tokens": (len(loaded) + 3) // 4,
            "source_mode": "portable-index",
        }

    def route_task(
        self,
        query: str,
        *,
        project_context: str | None = None,
        explicit_skills: list[str] | None = None,
        max_k: int = 5,
        load_selected_content: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        self._reload_if_needed()
        q_terms = _tokenize(query)
        c_terms = _tokenize(project_context) if project_context else []
        det_domains = _detect_domains(query)
        explicit_set = {s.lower() for s in (explicit_skills or [])}

        ranked: list[tuple[float, dict[str, Any], dict[str, float], bool]] = []
        for e in self._entries:
            if e.get("status", "active") != "active":
                continue
            sid = str(e.get("id", ""))
            name = str(e.get("name", sid))
            desc = str(e.get("description", ""))
            domains = [str(d) for d in e.get("domains", [])]
            caps = " ".join(e.get("capabilities", []))
            kws = " ".join(e.get("keywords", []))
            is_exp = sid.lower() in explicit_set or name.lower() in explicit_set

            intent = min(
                1.0,
                _overlap(q_terms, f"{sid} {name}") * 0.55
                + _overlap(q_terms, desc) * 0.30
                + _overlap(q_terms, kws) * 0.15,
            )
            ctx = _overlap(c_terms, f"{sid} {desc} {kws}") if c_terms else intent * 0.6
            dom = (
                0.35
                if not det_domains
                else sum(1 for d in det_domains if any(ed.lower() == d for ed in domains))
                / len(det_domains)
            )
            cap = max(_overlap(q_terms, caps), _overlap(q_terms, desc) * 0.8)
            avail = 1.0
            total = (
                1.0
                if is_exp
                else min(1.0, 0.30 * intent + 0.20 * ctx + 0.20 * dom + 0.20 * cap + 0.10 * avail)
            )
            bd = {
                "intent": round(intent, 3),
                "context": round(ctx, 3),
                "domain": round(dom, 3),
                "capability": round(cap, 3),
                "availability": avail,
                "total": round(total, 3),
            }
            ranked.append((total, e, bd, is_exp))

        ranked.sort(key=lambda x: (-x[0], str(x[1].get("id", ""))))
        selected: list[dict[str, Any]] = []
        abstained = True
        if ranked and (ranked[0][3] or ranked[0][0] >= 0.28):
            abstained = False
            top_score = ranked[0][0]
            thresh = max(0.28, top_score * 0.72)
            multi = len(det_domains) > 1
            for total, e, bd, is_exp in ranked[:max_k]:
                if (
                    is_exp
                    or not selected
                    or (total >= thresh and (multi or total >= top_score * 0.85))
                ):
                    selected.append(
                        {
                            "summary": {
                                "skill_id": e["id"],
                                "name": e.get("name", e["id"]),
                                "description": e.get("description", ""),
                                "domains": e.get("domains", []),
                                "capability_summary": ", ".join(e.get("capabilities", [])[:3]),
                                "dependencies": e.get("dependencies", []),
                                "version": e.get("version", "1.0.0"),
                                "status": e.get("status", "active"),
                                "source_id": e.get("source_ref", "registry-index"),
                                "score": bd["total"],
                            },
                            "breakdown": bd,
                            "explicitly_requested": is_exp,
                        }
                    )

        loaded_skills = []
        if load_selected_content and not abstained:
            for s in selected:
                lres = self.load_skill(s["summary"]["skill_id"], max_tokens=4000)
                if lres:
                    loaded_skills.append(lres)

        latency_ms = int((time.perf_counter() - started) * 1000)
        evt = {
            "query": query,
            "intent": ", ".join(det_domains) if det_domains else "general",
            "detected_domains": det_domains,
            "workflow_mode": "abstained"
            if abstained
            else ("single-expert" if len(selected) == 1 else "multi-expert"),
            "abstained": abstained,
            "candidates_evaluated": len(ranked),
            "selected_experts": selected,
            "resolved_dependencies": [],
            "loaded_skills": loaded_skills,
            "latency_ms": latency_ms,
            "source_mode": "portable-index",
            "index_path": str(self.index_path),
        }
        with self._lock:
            self._history.insert(
                0,
                {
                    "query": query,
                    "workflow_mode": evt["workflow_mode"],
                    "selected_skills": [s["summary"]["skill_id"] for s in selected],
                    "latency_ms": latency_ms,
                    "source_mode": "portable-index",
                },
            )
            self._history = self._history[:200]
        return evt

    def resolve_dependencies(self, skill_id: str) -> list[str]:
        self._reload_if_needed()
        e = self._by_id.get(skill_id)
        return list(e.get("dependencies", [])) if e else []

    def get_routing_history(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history[:limit])
