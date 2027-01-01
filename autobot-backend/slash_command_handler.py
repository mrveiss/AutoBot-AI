# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Slash Command Handler - Chat Command Processing System

This module provides a slash command system for the chat interface,
allowing users to access documentation, help, and other features
directly through chat commands.

Supported Commands:
- /docs [topic] - List or search documentation
- /help - Show available commands
- /status - Show system status
- /scan <target> - Start security assessment scan
- /security [list|resume|status] - Manage security assessments

Related Issues:
- #166 - Architecture Roadmap Phase 1 - Critical Fixes
- #260 - Security Assessment Workflow Manager
- #312 - Code Smell: Fix Feature Envy patterns
Created: 2025-01-26
Updated: 2025-12-06 - Refactored to fix Feature Envy with Command pattern
"""

import asyncio
import re
from abc import ABC, abstractmethod
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.singleton_factory import lazy_singleton
from slash_command_text import command_text

logger = get_logger(__name__)

ASSESSMENT_REFUSED = (
    "❌ The chat's assessment commands follow the same rules as their page; nothing was read or changed."
)
ASSESSMENT_FAILED = "❌ The assessment command failed. The reason is in the server log."
#: The request of the person whose chat turn is running; None (no signed-in request) is not admitted.
assessment_caller: ContextVar = ContextVar("slash_assessment_caller", default=None)

# Issue #380: Module-level cached category info to avoid repeated dict creation
_CATEGORY_INFO: Dict[str, str] = {
    "api": "🔌 API Reference - REST endpoints and integrations",
    "architecture": "🏗️ Architecture - System design and diagrams",
    "developer": "👨‍💻 Developer Guide - Setup and coding standards",
    "features": "✨ Features - Platform capabilities",
    "security": "🔒 Security - Security implementation",
    "deployment": "🚀 Deployment - Installation and setup",
    "agents": "🤖 Agents - Agent system documentation",
    "guides": "📖 Guides - How-to guides",
    "workflow": "🔄 Workflow - Workflow automation",
    "testing": "🧪 Testing - Test framework docs",
}

# Issue #380: Module-level severity emoji mapping to avoid repeated dict creation
_SEVERITY_EMOJIS: Dict[str, str] = {
    "critical": "🔴",
    "high": "🟠",
    "medium": "🟡",
    "low": "🔵",
    "info": "⚪",
}


class CommandType(Enum):
    """Supported slash command types."""

    DOCS = "docs"
    HELP = "help"
    STATUS = "status"
    SCAN = "scan"
    SECURITY = "security"
    SECRETS = "secrets"  # Issue #211 - Secrets Management
    UNKNOWN = "unknown"


@dataclass
class SlashCommandResult:
    """Result of executing a slash command."""

    success: bool
    command_type: CommandType
    content: str
    file_paths: List[str] = None

    def __post_init__(self):
        """Initialize default file_paths if not provided."""
        if self.file_paths is None:
            self.file_paths = []


# ============================================================================
# Command Pattern Implementation - Fixes Feature Envy
# ============================================================================


class Command(ABC):
    """
    Base command class following Command pattern.

    Each command encapsulates its own execution logic, preventing
    Feature Envy by keeping behavior with the data it operates on.
    """

    @abstractmethod
    async def execute(self) -> SlashCommandResult:
        """Execute the command and return result."""


class DocsCommand(Command):
    """Documentation browsing command."""

    def __init__(self, args: str | None, docs_base_path: Path, doc_categories: dict):
        """Initialize docs command with args and documentation paths."""
        self.args = args
        self.docs_base_path = docs_base_path
        self.doc_categories = doc_categories

    async def execute(self) -> SlashCommandResult:
        """Execute /docs command - list or search documentation."""
        # Issue #358 - avoid blocking
        if not await asyncio.to_thread(self.docs_base_path.exists):
            return SlashCommandResult(
                success=False,
                command_type=CommandType.DOCS,
                content="📁 Documentation directory not found.",
            )

        if not self.args:
            # List all documentation categories
            content = self._list_categories()
            return SlashCommandResult(
                success=True,
                command_type=CommandType.DOCS,
                content=content,
            )

        args_lower = self.args.lower().strip()

        # Check if it's a category request
        if args_lower in self.doc_categories:
            return await self._list_category_docs(args_lower)

        # Search for matching docs
        return await self._search_docs(self.args)

    def _list_categories(self) -> str:
        """Generate a list of documentation categories."""
        lines = [
            "## 📚 AutoBot Documentation",
            "",
            "Available categories (use `/docs <category>` to browse):",
            "",
        ]

        # Issue #380: Use module-level cached _CATEGORY_INFO
        for cat, desc in _CATEGORY_INFO.items():
            if (self.docs_base_path / self.doc_categories[cat]).exists():
                lines.append(f"  • `{cat}` - {desc}")

        lines.extend(
            [
                "",
                "**Quick Access:**",
                "  • `/docs api` - API documentation",
                "  • `/docs developer` - Developer guide",
                "  • `/docs <search term>` - Search all docs",
                "",
                "📄 **Main Index:** `docs/INDEX.md`",
            ]
        )

        return "\n".join(lines)

    async def _list_category_docs(self, category: str) -> SlashCommandResult:
        """List documents in a specific category."""
        cat_path = self.docs_base_path / self.doc_categories[category]

        # Issue #358 - avoid blocking
        if not await asyncio.to_thread(cat_path.exists):
            return SlashCommandResult(
                success=False,
                command_type=CommandType.DOCS,
                content=f"📁 Category '{category}' not found.",
            )

        files = []
        # Issue #358 - avoid blocking
        md_files = await asyncio.to_thread(lambda: sorted(cat_path.glob("*.md")))
        for f in md_files:
            files.append(f"  • `{f.name}` - {f.relative_to(self.docs_base_path)}")

        if not files:
            content = f"📁 No documentation files found in '{category}' category."
        else:
            lines = [
                f"## 📂 Documentation: {category.title()}",
                "",
                f"Found {len(files)} document(s):",
                "",
            ]
            lines.extend(files[:20])  # Limit to 20 files
            if len(files) > 20:
                lines.append(f"  ... and {len(files) - 20} more")
            lines.extend(
                [
                    "",
                    f"📍 Path: `docs/{self.doc_categories[category]}`",
                ]
            )
            content = "\n".join(lines)

        # Issue #358 - avoid blocking
        all_md_files = await asyncio.to_thread(lambda: list(cat_path.glob("*.md")))
        file_paths = [str(f.relative_to(self.docs_base_path)) for f in all_md_files]

        return SlashCommandResult(
            success=True,
            command_type=CommandType.DOCS,
            content=content,
            file_paths=file_paths[:20],
        )

    def _is_excluded_path(self, md_file_str_lower: str) -> bool:
        """
        Check if a file path should be excluded from search results.

        Issue #620.
        """
        return "archive" in md_file_str_lower or "legacy" in md_file_str_lower

    def _matches_query(self, md_file, query_lower: str) -> Path | None:
        """
        Check if a markdown file matches the search query.

        Issue #620.

        Returns:
            Relative path if matched, None otherwise.
        """
        md_file_str_lower = str(md_file).lower()
        if self._is_excluded_path(md_file_str_lower):
            return None

        rel_path = md_file.relative_to(self.docs_base_path)
        file_name = md_file.stem.lower().replace("_", " ").replace("-", " ")

        if query_lower in file_name or query_lower in str(rel_path).lower():
            return rel_path
        return None

    def _format_search_results(self, query: str, matches: List[Path]) -> str:
        """
        Format search results for display.

        Issue #620.
        """
        lines = [
            f"## 🔍 Search Results for '{query}'",
            "",
            f"Found {len(matches)} matching document(s):",
            "",
        ]
        for match in sorted(matches)[:15]:
            lines.append(f"  • `{match}`")
        if len(matches) > 15:
            lines.append(f"  ... and {len(matches) - 15} more")
        lines.extend(["", "💡 Use file browser or read directly for full content."])
        return "\n".join(lines)

    async def _search_docs(self, query: str) -> SlashCommandResult:
        """Search documentation for matching files. Issue #620: Refactored using Extract Method."""
        query_lower = query.lower()

        # Issue #358 - avoid blocking
        all_md_files = await asyncio.to_thread(lambda: list(self.docs_base_path.rglob("*.md")))

        matches = []
        for md_file in all_md_files:
            rel_path = self._matches_query(md_file, query_lower)
            if rel_path:
                matches.append(rel_path)

        if not matches:
            return SlashCommandResult(
                success=True,
                command_type=CommandType.DOCS,
                content=(f"🔍 No documentation found matching '{query}'.\n\n" "Try `/docs` to see categories."),
            )

        return SlashCommandResult(
            success=True,
            command_type=CommandType.DOCS,
            content=self._format_search_results(query, matches),
            file_paths=[str(m) for m in matches[:15]],
        )


class HelpCommand(Command):
    """Help information command."""

    HELP_CONTENT = """## 💡 AutoBot Chat Commands

**Available Commands:**

| Command | Description |
|---------|-------------|
| `/docs` | List documentation categories |
| `/docs <category>` | Browse a specific category |
| `/docs <search>` | Search documentation |
| `/help` | Show this help message |
| `/status` | Show system status |
| `/scan <target>` | Start security assessment scan |
| `/security` | Manage security assessments |
| `/secrets` | Manage secrets and credentials |

**Documentation Categories:**
  • `api` - API Reference
  • `architecture` - System Architecture
  • `developer` - Developer Guide
  • `features` - Platform Features
  • `security` - Security Docs
  • `deployment` - Deployment Guide
  • `agents` - Agent System
  • `guides` - How-to Guides

**Security Assessment:**
  • `/scan <network/24>` - Scan a network (e.g., target subnet)
  • `/scan host.com --training` - Scan with exploitation enabled
  • `/security list` - List active assessments
  • `/security status <id>` - Check assessment progress
  • `/security resume <id>` - Resume assessment

**Secrets Management:**
  • `/secrets list` - List all accessible secrets
  • `/secrets add <name> <type> <value>` - Add a secret
  • `/secrets show <name>` - View a secret's details
  • `/secrets delete <name>` - Delete a secret
  • `/secrets transfer <name>` - Transfer to general scope

**Examples:**
  • `/docs api` - Browse API documentation
  • `/docs redis` - Search for Redis-related docs
  • `/secrets add my-key api_key sk-xxx...` - Add an API key

💬 For general questions, just type normally without a slash command."""

    async def execute(self) -> SlashCommandResult:
        """Execute /help command. Issue #620."""
        return SlashCommandResult(success=True, command_type=CommandType.HELP, content=self.HELP_CONTENT)


class StatusCommand(Command):
    """System status command."""

    # Per-status glyphs for the aggregator's five states (api/system_health).
    _ICONS = {"ok": "✅", "degraded": "⚠️", "down": "❌", "not_applicable": "➖", "idle": "💤"}

    async def execute(self) -> SlashCommandResult:
        """Execute /status — report measured health, or say it is unknown.

        #14851: this imported ``services.consolidated_health_service``, which has
        never existed. The import is function-local, so it raised
        ModuleNotFoundError on every single call, and the surrounding
        ``except Exception`` answered with "Status: ✅ Running / The chat system
        is operational" — unconditionally, with no check behind it. A user asking
        /status during an outage was told everything was fine.
        """
        try:
            health = await self._measure_health()
        except Exception as exc:
            logger.warning("/status could not determine system health: %s", exc, exc_info=True)
            return self._undetermined(exc)
        return self._measured(health)

    @staticmethod
    async def _measure_health():
        """Run the canonical health aggregator, or raise.

        ``api/system_health`` is the single source of truth for
        ``/api/system/health``; /status now answers from the same place rather
        than from a service of its own.

        An empty probe registry is treated as a failure even though the
        aggregator reports it as ``ok``. "Nothing was checked" reading as
        healthy is the exact defect this command is being fixed for, and the
        aggregator's answer is right for its own contract — so it is clamped
        here, at the consumer, rather than by changing what /api/system/health
        returns.
        """
        from api.system_health import collect_system_health, list_registered_probes

        if not list_registered_probes():
            raise RuntimeError("no health probes are registered in this process — nothing was checked")
        return await collect_system_health()

    @classmethod
    def _measured(cls, health) -> SlashCommandResult:
        """Render a real measurement, naming every component that was checked."""
        components = "\n".join(
            f"  • {component.name}: {cls._ICONS.get(component.status, '❔')} {component.status}"
            for component in health.components
        )
        content = (
            "## ⚡ AutoBot System Status\n\n"
            f"**Overall Status:** {cls._ICONS.get(health.status, '❔')} {health.status.upper()}\n\n"
            f"**Components checked:** {len(health.components)}\n"
            f"{components}\n\n"
            f"**Measured at:** {health.timestamp.isoformat()}"
        )
        return SlashCommandResult(success=True, command_type=CommandType.STATUS, content=content)

    @staticmethod
    def _undetermined(reason: Exception) -> SlashCommandResult:
        """Say the check did not run. Never assert health that was not measured."""
        content = (
            "## ⚡ AutoBot System Status\n\n"
            "**Overall Status:** ❔ UNKNOWN — health could not be determined\n\n"
            "The health check did not run, so this is **not** a report that the "
            "system is working.\n\n"
            f"**Reason:** {type(reason).__name__}: {reason}\n\n"
            "Check the monitoring dashboard or the backend logs."
        )
        return SlashCommandResult(success=False, command_type=CommandType.STATUS, content=content)


class ScanCommand(Command):
    """Security scan initiation command."""

    def __init__(self, args: str | None):
        """Initialize scan command with target arguments."""
        self.args = args

    async def execute(self) -> SlashCommandResult:
        """Execute /scan command - Start a new security assessment."""
        if not self.args:
            return self._show_usage()

        # Parse the target and options
        scan_params = self._parse_scan_params(self.args)

        try:
            from services.security_workflow_manager import get_security_workflow_manager

            manager = get_security_workflow_manager()
            assessment = await manager.create_assessment(
                name=scan_params["name"],
                target=scan_params["target"],
                training_mode=scan_params["training_mode"],
            )

            return self._format_scan_result(assessment, scan_params["training_mode"])

        except Exception as e:
            logger.error("Failed to create security assessment: %s", e)
            return SlashCommandResult(
                success=False,
                command_type=CommandType.SCAN,
                content=ASSESSMENT_FAILED,
            )

    def _show_usage(self) -> SlashCommandResult:
        """Show scan command usage."""
        content = """## 🔍 Security Scan Command

**Usage:** `/scan <target> [options]`

**Examples:**
  • `/scan <target_host>` - Scan single host
  • `/scan <target_network/24>` - Scan network range
  • `/scan example.com` - Scan by hostname
  • `/scan <target_host> --training` - Enable training mode (exploitation)

**Options:**
  • `--training` - Enable exploitation phase (for authorized testing)
  • `--name <name>` - Custom assessment name

**Next Steps:**
1. Specify a target to begin scanning
2. The system will create a structured security assessment
3. Progress through phases: RECON → PORT_SCAN → ENUMERATION → VULN_ANALYSIS

💡 Use `/security list` to see existing assessments."""

        return SlashCommandResult(
            success=True,
            command_type=CommandType.SCAN,
            content=content,
        )

    def _parse_scan_params(self, args: str) -> dict:
        """Parse scan command parameters."""
        parts = args.split()
        target = parts[0]
        training_mode = "--training" in args.lower()

        # Extract custom name if provided
        assessment_name = f"Assessment: {target}"
        if "--name" in args.lower():
            name_idx = args.lower().find("--name")
            name_part = args[name_idx + 6 :].strip()
            if name_part:
                # Get first quoted string or word
                if name_part.startswith('"'):
                    end_quote = name_part.find('"', 1)
                    if end_quote > 0:
                        assessment_name = name_part[1:end_quote]
                else:
                    assessment_name = name_part.split()[0]

        return {
            "target": target,
            "training_mode": training_mode,
            "name": assessment_name,
        }

    def _format_scan_result(self, assessment, training_mode: bool) -> SlashCommandResult:
        """Format scan initiation result."""
        mode_emoji = "🎯" if training_mode else "🛡️"
        mode_text = "Training Mode (exploitation enabled)" if training_mode else "Safe Mode (no exploitation)"

        content = f"""## {mode_emoji} Security Assessment Started

**Assessment ID:** `{assessment.id[:8]}...`
**Name:** {assessment.name}
**Target:** {assessment.target}
**Mode:** {mode_text}
**Phase:** {assessment.phase.value}

**Current Phase:** INIT - Assessment initialized

**Next Steps:**
1. Begin reconnaissance with network discovery
2. Use nmap/masscan for port scanning
3. Enumerate services on discovered ports
4. Analyze for vulnerabilities

**Commands:**
  • `/security status {assessment.id[:8]}` - Check progress
  • `/security resume {assessment.id[:8]}` - Continue assessment

💡 The agent will guide you through each phase."""

        return SlashCommandResult(
            success=True,
            command_type=CommandType.SCAN,
            content=content,
        )


class SecurityCommand(Command):
    """Security assessment management command."""

    def __init__(self, args: str | None):
        """Initialize security command with subcommand arguments."""
        self.args = args

    async def execute(self) -> SlashCommandResult:
        """Execute /security command - Manage security assessments."""
        if not self.args:
            return self._show_usage()

        # Parse subcommand
        parts = self.args.strip().split(maxsplit=1)
        subcommand = parts[0].lower()
        sub_args = parts[1] if len(parts) > 1 else None

        try:
            from services.security_workflow_manager import (
                PHASE_DESCRIPTIONS,
                get_security_workflow_manager,
            )

            manager = get_security_workflow_manager()

            # Dispatch to appropriate subcommand
            subcommand_handlers = {
                "list": lambda: SecurityListSubcommand(manager).execute(),
                "status": lambda: SecurityStatusSubcommand(manager, sub_args).execute(),
                "resume": lambda: SecurityResumeSubcommand(manager, sub_args).execute(),
                "phases": lambda: SecurityPhasesSubcommand(PHASE_DESCRIPTIONS).execute(),
            }

            handler = subcommand_handlers.get(subcommand)
            if handler:
                return await handler()
            else:
                return SlashCommandResult(
                    success=False,
                    command_type=CommandType.SECURITY,
                    content=(f"❓ Unknown subcommand: `{subcommand}`\n\n" "Use `/security` for available commands."),
                )

        except Exception as e:
            logger.error("Security command failed: %s", e)
            return SlashCommandResult(
                success=False,
                command_type=CommandType.SECURITY,
                content=ASSESSMENT_FAILED,
            )

    def _show_usage(self) -> SlashCommandResult:
        """Show security command usage."""
        content = """## 🔒 Security Assessment Commands

**Usage:** `/security <subcommand> [options]`

**Subcommands:**

| Command | Description |
|---------|-------------|
| `/security list` | List all active assessments |
| `/security status <id>` | Show assessment status |
| `/security resume <id>` | Resume an assessment |
| `/security phases` | Show workflow phases |

**Quick Start:**
  • `/scan <target_network/24>` - Start new scan
  • `/security list` - See active assessments
  • `/security status abc123` - Check specific assessment

**Workflow Phases:**
INIT → RECON → PORT_SCAN → ENUMERATION → VULN_ANALYSIS → REPORTING"""

        return SlashCommandResult(
            success=True,
            command_type=CommandType.SECURITY,
            content=content,
        )


class SecurityListSubcommand(Command):
    """List active security assessments."""

    def __init__(self, manager):
        """Initialize list subcommand with security manager."""
        self.manager = manager

    async def execute(self) -> SlashCommandResult:
        """List active security assessments."""
        assessments = await self.manager.list_active_assessments()

        if not assessments:
            content = self._format_empty_list()
        else:
            content = self._format_assessment_list(assessments)

        return SlashCommandResult(
            success=True,
            command_type=CommandType.SECURITY,
            content=content,
        )

    def _format_empty_list(self) -> str:
        """Format empty assessment list message."""
        return """## 📋 Active Security Assessments

No active assessments found.

**Start a new scan:**
  • `/scan <target_network/24>` - Scan a network
  • `/scan example.com` - Scan a host"""

    def _format_assessment_list(self, assessments: list) -> str:
        """Format assessment list display."""
        lines = [
            "## 📋 Active Security Assessments",
            "",
            f"Found {len(assessments)} active assessment(s):",
            "",
        ]

        phase_emojis = {
            "INIT": "🔵",
            "RECON": "🔍",
            "PORT_SCAN": "📡",
            "ENUMERATION": "📊",
            "VULN_ANALYSIS": "⚠️",
            "EXPLOITATION": "🎯",
            "REPORTING": "📝",
            "COMPLETE": "✅",
            "ERROR": "❌",
        }

        for a in assessments[:10]:
            emoji = phase_emojis.get(a.phase.value, "⚪")
            host_count = len(a.hosts)
            vuln_count = sum(len(h.vulnerabilities) for h in a.hosts)

            lines.append(
                f"  {emoji} `{a.id[:8]}` | **{a.name}** | " f"{a.phase.value} | {host_count} hosts, {vuln_count} vulns"
            )

        if len(assessments) > 10:
            lines.append(f"  ... and {len(assessments) - 10} more")

        lines.extend(
            [
                "",
                "**Commands:**",
                "  • `/security status <id>` - View details",
                "  • `/security resume <id>` - Continue assessment",
            ]
        )

        return "\n".join(lines)


class SecurityStatusSubcommand(Command):
    """Get status of a specific assessment."""

    def __init__(self, manager, assessment_id: str | None):
        """Initialize status subcommand with manager and assessment ID."""
        self.manager = manager
        self.assessment_id = assessment_id

    async def execute(self) -> SlashCommandResult:
        """Get status of a specific assessment."""
        if not self.assessment_id:
            return SlashCommandResult(
                success=False,
                command_type=CommandType.SECURITY,
                content="❌ Please provide an assessment ID: `/security status <id>`",
            )

        # Find assessment
        assessment = await self._find_assessment(self.assessment_id)
        if not assessment:
            return SlashCommandResult(
                success=False,
                command_type=CommandType.SECURITY,
                content=f"❌ Assessment not found: `{self.assessment_id}`",
            )

        summary = await self.manager.get_assessment_summary(assessment.id)
        content = self._format_status(assessment, summary)

        return SlashCommandResult(
            success=True,
            command_type=CommandType.SECURITY,
            content=content,
        )

    async def _find_assessment(self, assessment_id: str):
        """Find assessment by ID or prefix."""
        assessments = await self.manager.list_active_assessments()
        for a in assessments:
            if a.id.startswith(assessment_id):
                return a

        # Try to load directly
        return await self.manager.get_assessment(assessment_id)

    def _format_status(self, assessment, summary: dict) -> str:
        """Format assessment status display."""
        # Build severity display
        severity_lines = []
        for sev, count in summary.get("stats", {}).get("severity_distribution", {}).items():
            sev_emoji = _SEVERITY_EMOJIS.get(sev.lower(), "⚪")
            severity_lines.append(f"    {sev_emoji} {sev.upper()}: {count}")

        severity_text = "\n".join(severity_lines) if severity_lines else "    No vulnerabilities found yet"

        return f"""## 🔒 Assessment Status

**ID:** `{assessment.id[:8]}...`
**Name:** {assessment.name}
**Target:** {assessment.target}
**Phase:** {assessment.phase.value}
**Training Mode:** {'✅ Enabled' if assessment.training_mode else '❌ Disabled'}

**Statistics:**
  • Hosts: {summary['stats']['hosts']}
  • Open Ports: {summary['stats']['ports']}
  • Services: {summary['stats']['services']}
  • Vulnerabilities: {summary['stats']['vulnerabilities']}

**Severity Distribution:**
{severity_text}

**Phase Description:** {summary.get('phase_description', 'N/A')}

**Next Actions:** {', '.join(summary.get('next_actions', [])[:3]) or 'N/A'}

**Commands:**
  • `/security resume {assessment.id[:8]}` - Continue this assessment"""


class SecurityResumeSubcommand(Command):
    """Resume a security assessment."""

    def __init__(self, manager, assessment_id: str | None):
        """Initialize resume subcommand with manager and assessment ID."""
        self.manager = manager
        self.assessment_id = assessment_id

    async def execute(self) -> SlashCommandResult:
        """Resume a security assessment."""
        if not self.assessment_id:
            return SlashCommandResult(
                success=False,
                command_type=CommandType.SECURITY,
                content="❌ Please provide an assessment ID: `/security resume <id>`",
            )

        # Find assessment
        assessment = await self._find_assessment(self.assessment_id)
        if not assessment:
            return SlashCommandResult(
                success=False,
                command_type=CommandType.SECURITY,
                content=f"❌ Assessment not found: `{self.assessment_id}`",
            )

        summary = await self.manager.get_assessment_summary(assessment.id)
        content = self._format_resume(assessment, summary)

        return SlashCommandResult(
            success=True,
            command_type=CommandType.SECURITY,
            content=content,
        )

    async def _find_assessment(self, assessment_id: str):
        """Find assessment by ID or prefix."""
        assessments = await self.manager.list_active_assessments()
        for a in assessments:
            if a.id.startswith(assessment_id):
                return a

        # Try to load directly
        return await self.manager.get_assessment(assessment_id)

    def _format_resume(self, assessment, summary: dict) -> str:
        """Format resume message."""
        return f"""## 🔄 Resuming Security Assessment

**Assessment:** {assessment.name}
**ID:** `{assessment.id[:8]}...`
**Current Phase:** {assessment.phase.value}
**Target:** {assessment.target}

**Progress:**
  • Hosts discovered: {summary['stats']['hosts']}
  • Ports scanned: {summary['stats']['ports']}
  • Services enumerated: {summary['stats']['services']}
  • Vulnerabilities found: {summary['stats']['vulnerabilities']}

**Phase Description:** {summary.get('phase_description', 'N/A')}

**Recommended Actions:**
{chr(10).join(f'  • {action}' for action in summary.get('next_actions', [])[:5])}

💡 The agent is ready to continue. Describe your next action or ask for guidance."""


class SecurityPhasesSubcommand(Command):
    """Show security workflow phases."""

    def __init__(self, phase_descriptions: dict):
        """Initialize security phases subcommand with phase descriptions mapping."""
        self.phase_descriptions = phase_descriptions

    async def execute(self) -> SlashCommandResult:
        """Show security workflow phases."""
        content = self._format_phases()
        return SlashCommandResult(
            success=True,
            command_type=CommandType.SECURITY,
            content=content,
        )

    def _format_phases(self) -> str:
        """Format phases display."""
        lines = [
            "## 🔄 Security Assessment Phases",
            "",
            "The security workflow follows these phases:",
            "",
        ]

        phase_emojis = {
            "INIT": "🔵",
            "RECON": "🔍",
            "PORT_SCAN": "📡",
            "ENUMERATION": "📊",
            "VULN_ANALYSIS": "⚠️",
            "EXPLOITATION": "🎯",
            "REPORTING": "📝",
            "COMPLETE": "✅",
            "ERROR": "❌",
        }

        for phase, info in self.phase_descriptions.items():
            emoji = phase_emojis.get(phase, "⚪")
            desc = info.get("description", "")
            actions = info.get("actions", [])

            lines.append(f"**{emoji} {phase}**")
            lines.append(f"  {desc}")
            if actions:
                lines.append(f"  Actions: {', '.join(actions[:4])}")
            lines.append("")

        lines.extend(
            [
                "**Workflow:**",
                "```",
                "INIT → RECON → PORT_SCAN → ENUMERATION → VULN_ANALYSIS → REPORTING",
                "                                    ↓",
                "                          EXPLOITATION (training mode)",
                "```",
            ]
        )

        return "\n".join(lines)


class UnknownCommand(Command):
    """Handler for unknown commands."""

    async def execute(self) -> SlashCommandResult:
        """Handle unknown commands."""
        return SlashCommandResult(
            success=False,
            command_type=CommandType.UNKNOWN,
            content="❓ Unknown command. Type `/help` to see available commands.",
        )


# ============================================================================
# Main Handler - Delegates to Command Objects
# ============================================================================


class SlashCommandHandler:
    """
    Handler for slash commands in the chat interface.

    Detects and processes commands starting with '/' character,
    providing quick access to documentation and system features.

    Refactored to use Command pattern to fix Feature Envy code smells.
    Each command type is now a separate class that encapsulates its
    own execution logic.
    """

    def __init__(self, docs_base_path: str = "docs"):
        """
        Initialize the slash command handler.

        Args:
            docs_base_path: Base path to documentation directory
        """
        self.docs_base_path = Path(docs_base_path)
        self._command_pattern = re.compile(r"^/(\w+)(?:@\w+)?(?:\s+(.*))?$", re.IGNORECASE)

        # Documentation category mappings
        self.doc_categories = {
            "api": "api/",
            "architecture": "architecture/",
            "developer": "developer/",
            "features": "features/",
            "security": "security/",
            "deployment": "deployment/",
            "agents": "agents/",
            "guides": "guides/",
            "workflow": "workflow/",
            "testing": "testing/",
        }

        logger.info("SlashCommandHandler initialized with docs path: %s", docs_base_path)

    def is_slash_command(self, message: str) -> bool:
        """
        Check if a message is a slash command.

        Args:
            message: User message to check

        Returns:
            True if the message starts with '/' and matches command pattern
        """
        if not message or not command_text(message):
            return False
        return bool(self._command_pattern.match(command_text(message)))

    def parse_command(self, message: str) -> tuple:
        """
        Parse a slash command into command type and arguments.

        Args:
            message: Slash command message

        Returns:
            Tuple of (CommandType, argument_string or None)
        """
        match = self._command_pattern.match(command_text(message))
        if not match:
            return CommandType.UNKNOWN, None

        cmd = match.group(1).lower()
        args = match.group(2).strip() if match.group(2) else None

        command_map = {
            "docs": CommandType.DOCS,
            "doc": CommandType.DOCS,
            "documentation": CommandType.DOCS,
            "help": CommandType.HELP,
            "h": CommandType.HELP,
            "status": CommandType.STATUS,
            "st": CommandType.STATUS,
            # Security assessment commands (#260)
            "scan": CommandType.SCAN,
            "nmap": CommandType.SCAN,
            "security": CommandType.SECURITY,
            "sec": CommandType.SECURITY,
            "assessment": CommandType.SECURITY,
            # Secrets management commands (#211)
            "secrets": CommandType.SECRETS,
            "secret": CommandType.SECRETS,
        }

        return command_map.get(cmd, CommandType.UNKNOWN), args

    async def execute(
        self,
        message: str,
        chat_id: str | None = None,
    ) -> SlashCommandResult:
        """
        Execute a slash command and return the result.

        Args:
            message: Slash command message
            chat_id: Chat context for scoped commands (#1641)

        Returns:
            SlashCommandResult with execution outcome
        """
        cmd_type, args = self.parse_command(message)

        # Create appropriate command object - Tell, Don't Ask
        command = self._create_command(cmd_type, args, chat_id)
        return await command.execute()

    def _get_command_factories(
        self,
        chat_id: str | None = None,
    ) -> Dict[CommandType, callable]:
        """Get command type to factory mapping (Issue #315)."""
        return {
            CommandType.DOCS: lambda args: DocsCommand(args, self.docs_base_path, self.doc_categories),
            CommandType.HELP: lambda args: HelpCommand(),
            CommandType.STATUS: lambda args: StatusCommand(),
            CommandType.SCAN: lambda args: _AssessmentCommand(ScanCommand(args), CommandType.SCAN),
            CommandType.SECURITY: lambda args: _AssessmentCommand(SecurityCommand(args), CommandType.SECURITY),
            CommandType.SECRETS: lambda args: _secrets_command(args, chat_id),
        }

    def _create_command(
        self,
        cmd_type: CommandType,
        args: str | None,
        chat_id: str | None = None,
    ) -> Command:
        """
        Create the appropriate command object (#315, #1641).

        Factory method that encapsulates command creation logic.
        Chat_id is passed as parameter to avoid singleton race (#1641).
        """
        factories = self._get_command_factories(chat_id)
        if cmd_type in factories:
            return factories[cmd_type](args)
        return UnknownCommand()


class _AssessmentCommand(Command):
    """``/scan`` and ``/security`` run for whoever their REST routes admit, and for nobody else."""

    def __init__(self, command: Command, command_type: CommandType):
        self.command = command
        self.command_type = command_type

    async def execute(self) -> SlashCommandResult:
        from auth_middleware import check_admin_permission

        request = assessment_caller.get()
        try:
            if request is not None and await check_admin_permission(request):
                return await self.command.execute()
        except Exception as exc:  # noqa: BLE001 -- a caller that cannot be established is not admitted
            logger.warning("Assessment command refused: %s", describe_failure(exc))
        return SlashCommandResult(success=False, command_type=self.command_type, content=ASSESSMENT_REFUSED)


def _secrets_command(args: str | None, chat_id: str | None) -> Command:
    """``/secrets`` with no caller, so it is refused: a caller comes only from a chat request (#24470)."""
    from slash_secrets_command import SecretsCommand  # it builds on this module's Command

    return SecretsCommand(args, chat_id)


# Module-level instance for easy access (thread-safe)
get_slash_command_handler = lazy_singleton(SlashCommandHandler)
