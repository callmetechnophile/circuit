"""Least-privilege GitHub REST & read-only `gh` CLI adapters."""

from adapters.github.gh_cli import GitHubCliAdapter, parse_and_validate_repo

__all__ = ["GitHubCliAdapter", "parse_and_validate_repo"]
