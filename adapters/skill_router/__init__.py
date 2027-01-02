"""CIRCUIT adapter bridging universal MCP skill tools to the Skill Router runtime."""

from adapters.skill_router.client import SkillRouterMcpClient, SkillRouterMcpError
from adapters.skill_router.service import SkillRouterBridgeService

__all__ = [
    "SkillRouterBridgeService",
    "SkillRouterMcpClient",
    "SkillRouterMcpError",
]
