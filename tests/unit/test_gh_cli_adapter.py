"""Unit tests for the safe, allowlisted, read-only GitHub CLI (`gh`) adapter."""

from __future__ import annotations

import json
import subprocess

import pytest

from adapters.github.gh_cli import GitHubCliAdapter, parse_and_validate_repo
from ecb.domain.exceptions import ValidationDomainError


def test_parse_and_validate_repo_accepts_slug_and_github_url() -> None:
    assert parse_and_validate_repo("callmetechnophile/circuit") == "callmetechnophile/circuit"
    assert (
        parse_and_validate_repo("https://github.com/callmetechnophile/circuit.git")
        == "callmetechnophile/circuit"
    )
    with pytest.raises(ValidationDomainError):
        parse_and_validate_repo("")
    with pytest.raises(ValidationDomainError):
        parse_and_validate_repo("https://evil.example.com/a/b")
    with pytest.raises(ValidationDomainError):
        parse_and_validate_repo("owner/repo;rm -rf /")


def test_gh_adapter_allowlist_redaction_and_truncation() -> None:
    seen_args: list[list[str]] = []

    def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
        seen_args.append(args)
        if args[1:3] == ["repo", "view"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=json.dumps(
                    {
                        "nameWithOwner": "callmetechnophile/circuit",
                        "defaultBranchRef": {"name": "main"},
                        "pushedAt": "2026-12-26T20:00:00Z",
                        "visibility": "PUBLIC",
                        "url": "https://github.com/callmetechnophile/circuit",
                    }
                ),
                stderr="",
            )
        if args[1:3] == ["run", "list"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=json.dumps(
                    [
                        {
                            "databaseId": 123,
                            "workflowName": "CI",
                            "headBranch": "main",
                            "headSha": "abcdef1234567890",
                            "status": "completed",
                            "conclusion": "success",
                            "createdAt": "2026-12-26T20:00:00Z",
                            "url": "https://github.com/callmetechnophile/circuit/actions/runs/123",
                        }
                    ]
                ),
                stderr="",
            )
        if args[1:3] == ["api", "repos/callmetechnophile/circuit/branches/main"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="deadbeef1234567890abcdef1234567890abcdef\n", stderr=""
            )
        if args[1:3] == ["api", "repos/callmetechnophile/circuit/branches/deleted-br"]:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="Branch not found (404)")
        if args[1:3] == ["pr", "list"]:
            return subprocess.CompletedProcess(args, 0, stdout="[]", stderr="")
        if args[1:3] == ["run", "view"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout="err ghp_0123456789abcdef0123 " + ("x" * 600),
                stderr="",
            )
        if args[1:3] == ["issue", "list"]:
            return subprocess.CompletedProcess(args, 0, stdout="[]", stderr="")
        raise AssertionError(f"Unexpected gh command: {args}")

    gh = GitHubCliAdapter(runner=fake_runner)
    st = gh.repo_status("callmetechnophile/circuit")
    assert st["available"] is True
    assert st["default_branch"] == "main"
    assert st["branch"] == "main"
    # Authoritative branch ref SHA is independent from lagging workflow-run SHA (abcdef1)
    assert st["head_sha"] == "deadbeef1234567890abcdef1234567890abcdef"
    assert st["head_status"] == "verified"
    assert st["fetched_at"] is not None
    assert st["open_pr_count"] == 0
    assert st["recent_runs"][0]["sha"] == "abcdef1"

    # Deleted / failing branch ref marks head_sha UNKNOWN (never returns stale SHA)
    st_gone = gh.repo_status("callmetechnophile/circuit", branch="deleted-br")
    assert st_gone["head_sha"] is None
    assert st_gone["head_status"] == "unknown"
    assert st_gone["head_error"] is not None

    logs = gh.ci_logs("callmetechnophile/circuit", 123, max_chars=150)
    assert logs["available"] is True
    assert logs["truncated"] is True
    assert "ghp_" not in logs["logs"]
    assert "[REDACTED]" in logs["logs"]

    with pytest.raises(ValidationDomainError):
        gh.prs("callmetechnophile/circuit", state="invalid")
    with pytest.raises(ValidationDomainError):
        gh.ci_runs("callmetechnophile/circuit", branch="main;whoami")
    with pytest.raises(ValidationDomainError):
        gh.ci_logs("callmetechnophile/circuit", -1)
    assert gh.issues("callmetechnophile/circuit")["available"] is True
    assert all(a[0] == "gh" for a in seen_args)


def test_gh_adapter_degrades_cleanly_on_error() -> None:
    def fail_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args, 1, stdout="", stderr="not logged in gho_ABCDEFGH1234567890"
        )

    gh = GitHubCliAdapter(runner=fail_runner)
    res = gh.ci_runs("callmetechnophile/circuit")
    assert res["available"] is False
    assert "gho_" not in res["reason"]
    assert "[REDACTED]" in res["reason"]
