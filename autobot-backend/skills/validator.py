# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Skill Validator (Phase 5)

Validates a generated skill package before storing as a draft.
Checks: SKILL.md frontmatter, Python syntax, MCP server starts.
"""

import ast
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

import yaml

from autobot_shared.frontmatter import split_frontmatter
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

_TEST_TIMEOUT: float = config.timeout.skill_test


@dataclass
class SkillPackageValidation:
    """Result of validating a skill package."""

    valid: bool
    errors: List[str] = field(default_factory=list)
    tools_found: List[str] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)


class SkillValidator:
    """Validates skill packages by checking syntax and optionally running the MCP server."""

    async def validate(self, skill_md: str, skill_py: str | None = None) -> SkillPackageValidation:
        """Run all validation checks and return a SkillPackageValidation.

        Checks manifest, Python syntax, and MCP server startup (if skill_py provided).
        """
        errors: List[str] = []
        tools_found: List[str] = []
        details: Dict[str, Any] = {}

        errors.extend(_check_manifest(skill_md))
        if skill_py:
            errors.extend(_check_python_syntax(skill_py))
            if not errors:
                mcp_errors, tools_found, left_out = await self._check_mcp_server(skill_py)
                if left_out:  # the count only: what a refused definition says is not repeated (#23752)
                    details["tools_left_out"] = left_out
                errors.extend(mcp_errors)

        return SkillPackageValidation(
            valid=len(errors) == 0,
            errors=errors,
            tools_found=tools_found,
            details=details,
        )

    @staticmethod
    async def _check_mcp_server(skill_py: str) -> Tuple[List[str], List[str], int]:
        """Start the MCP server in isolation and list its tools: (errors, tool names, how many were left out)."""
        from skills.mcp_process import MCPProcessManager

        # Deliberately create a fresh manager for validation isolation (not the production singleton)
        mgr = MCPProcessManager()
        errors: List[str] = []
        tools: List[str] = []
        left_out = 0
        try:
            await mgr.start("_validation_tmp", skill_py)
            tool_list = await mgr.list_tools("_validation_tmp")
            tools = [t["name"] for t in tool_list]
            left_out = tool_list.left_out
            if not tools:
                errors.append("MCP server started but listed no tool that can be used")
        except RuntimeError as exc:
            errors.append(f"MCP server failed to start: {exc}")
        finally:
            await mgr.stop("_validation_tmp")
        return errors, tools, left_out


def _check_manifest(skill_md: str) -> List[str]:
    """Validate SKILL.md has required YAML frontmatter with name, description, tools."""
    errors: List[str] = []
    raw, _ = split_frontmatter(skill_md)
    if raw is None:
        errors.append("SKILL.md missing YAML frontmatter (--- block)")
        return errors
    try:
        manifest = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        errors.append(f"Invalid YAML frontmatter: {exc}")
        return errors
    for required_field in ("name", "description", "tools"):
        if not manifest.get(required_field):
            errors.append(f"Manifest missing required field: {required_field}")
    return errors


def _check_python_syntax(skill_py: str) -> List[str]:
    """Check skill.py content for Python syntax errors using ast.parse."""
    try:
        ast.parse(skill_py)
        return []
    except SyntaxError as exc:
        return [f"syntax error in skill.py at line {exc.lineno}: {exc.msg}"]
