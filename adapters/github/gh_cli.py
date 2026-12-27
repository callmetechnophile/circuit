"""Safe, allowlisted, read-only GitHub CLI (`gh`) adapter for CIRCUIT MCP tools.

Never executes arbitrary shell commands (`shell=False`, fixed argument arrays).
Locks every query to a validated `owner/name` repository, redacts secret patterns,
and truncates logs for token efficiency.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from ecb.awareness.models import redact_secrets
from ecb.domain.exceptions import ValidationDomainError

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")
_ALLOWED_PR_STATES = frozenset({"open", "closed", "merged", "all"})
_ALLOWED_ISSUE_STATES = frozenset({"open", "closed", "all"})

RunnerFn = Callable[[list[str]], subprocess.CompletedProcess[str]]


def parse_and_validate_repo(raw: str | None) -> str:
    """Extract and strictly validate `owner/name` from a GitHub URL or slug."""
    text = (raw or "").strip().removesuffix(".git").strip("/")
    if not text:
        raise ValidationDomainError(
            "Project has no configured GitHub repository (set project repo_url or ECB_GITHUB_REPO)."
        )
    if text.startswith(("https://", "http://")):
        parsed = urlparse(text)
        if (parsed.hostname or "").lower() != "github.com":
            raise ValidationDomainError(
                f"Only github.com repositories are supported (got '{parsed.hostname}')."
            )
        text = parsed.path.strip("/").removesuffix(".git")
    parts = text.split("/")
    slug = f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else text
    if not _REPO_RE.match(slug):
        raise ValidationDomainError(f"Invalid GitHub repository slug: '{raw}'.")
    return slug


def _default_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
        shell=False,
    )


def _truncate(text: str, max_chars: int) -> tuple[str, bool]:
    cap = max(100, min(max_chars, 20000))
    if len(text) <= cap:
        return text, False
    return text[:cap] + f"\n... [truncated {len(text) - cap} chars]", True


class GitHubCliAdapter:
    """Allowlisted read-only wrapper around the local `gh` CLI."""

    def __init__(self, *, runner: RunnerFn | None = None) -> None:
        self._runner = runner or _default_runner

    def _exec(self, args: list[str]) -> tuple[bool, str, str]:
        if self._runner is _default_runner and not shutil.which("gh"):
            return False, "", "The 'gh' CLI is not installed or not on PATH."
        try:
            proc = self._runner(["gh", *args])
        except Exception as exc:
            return False, "", f"gh invocation failed: {type(exc).__name__}"
        out = str(redact_secrets(proc.stdout or ""))
        err = str(redact_secrets(proc.stderr or ""))
        return proc.returncode == 0, out, err.strip()[:400]

    def branch_head(self, repo: str, branch: str) -> dict[str, Any]:
        """Look up the authoritative live branch HEAD SHA via `gh api` (not workflow runs)."""
        slug = parse_and_validate_repo(repo)
        cleaned = branch.strip()
        if not _BRANCH_RE.match(cleaned):
            raise ValidationDomainError(f"Invalid branch name '{branch}'.")
        ok, out, err = self._exec(
            ["api", f"repos/{slug}/branches/{cleaned}", "--jq", ".commit.sha"]
        )
        sha = out.strip()
        if not ok or not sha or not re.match(r"^[0-9a-fA-F]{7,40}$", sha):
            return {
                "branch": cleaned,
                "head_sha": None,
                "head_status": "unknown",
                "head_error": err or "branch ref lookup failed",
            }
        return {
            "branch": cleaned,
            "head_sha": sha,
            "head_status": "verified",
            "head_error": None,
        }

    def repo_status(
        self, repo: str, *, branch: str | None = None, run_limit: int = 5
    ) -> dict[str, Any]:
        slug = parse_and_validate_repo(repo)
        fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        ok_r, out_r, err_r = self._exec(
            [
                "repo",
                "view",
                slug,
                "--json",
                "nameWithOwner,defaultBranchRef,pushedAt,visibility,url",
            ]
        )
        if not ok_r:
            return {
                "available": False,
                "repo": slug,
                "branch": branch,
                "head_sha": None,
                "head_status": "unknown",
                "head_error": err_r or "gh repo view failed",
                "fetched_at": fetched_at,
                "reason": err_r or "gh repo view failed",
            }
        info = json.loads(out_r)
        default_branch = (info.get("defaultBranchRef") or {}).get("name", "main")
        target_branch = (branch or default_branch).strip()

        ref = self.branch_head(slug, target_branch)
        runs_res = self.ci_runs(slug, branch=branch, limit=run_limit)
        prs_res = self.prs(slug, state="open", limit=10)
        return {
            "available": True,
            "repo": info.get("nameWithOwner", slug),
            "default_branch": default_branch,
            "branch": ref["branch"],
            "head_sha": ref["head_sha"],
            "head_status": ref["head_status"],
            "head_error": ref["head_error"],
            "fetched_at": fetched_at,
            "visibility": info.get("visibility"),
            "pushed_at": info.get("pushedAt"),
            "url": info.get("url"),
            "open_pr_count": len(prs_res.get("prs", [])) if prs_res.get("available") else None,
            "recent_runs": runs_res.get("runs", []) if runs_res.get("available") else [],
            "trust_label": "external_github_fact",
        }

    def prs(self, repo: str, *, state: str = "open", limit: int = 10) -> dict[str, Any]:
        slug = parse_and_validate_repo(repo)
        st = state.strip().lower()
        if st not in _ALLOWED_PR_STATES:
            raise ValidationDomainError(f"Unsupported PR state '{state}'.")
        lim = max(1, min(limit, 50))
        ok, out, err = self._exec(
            [
                "pr",
                "list",
                "--repo",
                slug,
                "--state",
                st,
                "--limit",
                str(lim),
                "--json",
                "number,title,state,headRefName,baseRefName,url,updatedAt",
            ]
        )
        if not ok:
            return {"available": False, "repo": slug, "reason": err or "gh pr list failed"}
        return {
            "available": True,
            "repo": slug,
            "state": st,
            "prs": json.loads(out or "[]"),
            "trust_label": "external_github_fact",
        }

    def ci_runs(
        self, repo: str, *, branch: str | None = None, limit: int = 10
    ) -> dict[str, Any]:
        slug = parse_and_validate_repo(repo)
        lim = max(1, min(limit, 50))
        args = ["run", "list", "--repo", slug, "--limit", str(lim)]
        if branch:
            cleaned = branch.strip()
            if not _BRANCH_RE.match(cleaned):
                raise ValidationDomainError(f"Invalid branch name '{branch}'.")
            args.extend(["--branch", cleaned])
        args.extend(
            [
                "--json",
                "databaseId,workflowName,headBranch,headSha,status,conclusion,createdAt,url",
            ]
        )
        ok, out, err = self._exec(args)
        if not ok:
            return {"available": False, "repo": slug, "reason": err or "gh run list failed"}
        raw_runs = json.loads(out or "[]")
        compact = [
            {
                "run_id": r.get("databaseId"),
                "workflow": r.get("workflowName"),
                "branch": r.get("headBranch"),
                "sha": str(r.get("headSha") or "")[:7],
                "status": r.get("status"),
                "conclusion": r.get("conclusion"),
                "created_at": r.get("createdAt"),
                "url": r.get("url"),
            }
            for r in raw_runs
        ]
        return {
            "available": True,
            "repo": slug,
            "runs": compact,
            "trust_label": "external_github_fact",
        }

    def ci_logs(self, repo: str, run_id: int, *, max_chars: int = 4000) -> dict[str, Any]:
        slug = parse_and_validate_repo(repo)
        if run_id <= 0:
            raise ValidationDomainError("run_id must be a positive integer.")
        ok, out, err = self._exec(
            ["run", "view", str(run_id), "--repo", slug, "--log-failed"]
        )
        if not ok:
            return {"available": False, "repo": slug, "run_id": run_id, "reason": err}
        text, truncated = _truncate(out, max_chars)
        return {
            "available": True,
            "repo": slug,
            "run_id": run_id,
            "truncated": truncated,
            "logs": text,
            "trust_label": "external_github_fact",
        }

    def issues(self, repo: str, *, state: str = "open", limit: int = 15) -> dict[str, Any]:
        slug = parse_and_validate_repo(repo)
        st = state.strip().lower()
        if st not in _ALLOWED_ISSUE_STATES:
            raise ValidationDomainError(f"Unsupported issue state '{state}'.")
        lim = max(1, min(limit, 50))
        ok, out, err = self._exec(
            [
                "issue",
                "list",
                "--repo",
                slug,
                "--state",
                st,
                "--limit",
                str(lim),
                "--json",
                "number,title,state,labels,url,updatedAt",
            ]
        )
        if not ok:
            return {"available": False, "repo": slug, "reason": err or "gh issue list failed"}
        return {
            "available": True,
            "repo": slug,
            "state": st,
            "issues": json.loads(out or "[]"),
            "trust_label": "external_github_fact",
        }
