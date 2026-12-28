# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Integration Router Loader

This module handles loading of integration-related API routers.
These routers provide integrations with external services and platforms
including cloud providers, CI/CD systems, databases, communication tools, etc.

Issue #4203: Consolidates integration routers into a dedicated registry module.
"""

from typing import List, Tuple

from .loader import load_router_group

# Issue #4203: Router configurations as data instead of repetitive code blocks
# Format: (module_path, prefix, tags, name)
INTEGRATION_ROUTER_CONFIGS: List[Tuple[str, str, List[str], str]] = [
    # Cloud integrations
    (
        "api.integration_cloud",
        "/integrations/cloud",
        ["integrations-cloud"],
        "integration_cloud",
    ),
    # CI/CD integrations
    (
        "api.integration_cicd",
        "/integrations/cicd",
        ["integrations-cicd"],
        "integration_cicd",
    ),
    # Database integrations
    (
        "api.integration_database",
        "/integrations/database",
        ["integrations-database"],
        "integration_database",
    ),
    # Project management integrations
    (
        "api.integration_project_management",
        "/integrations/project-management",
        ["integrations-project-management"],
        "integration_project_management",
    ),
    # Communication integrations
    (
        "api.integration_communication",
        "/integrations/communication",
        ["integrations-communication"],
        "integration_communication",
    ),
    # #23307: owner-only per-session remote approval target (routes carry their own /chat/sessions path)
    ("api.session_remote_approval", "", ["chat-sessions"], "session_remote_approval"),
    # Version control integrations
    (
        "api.integration_version_control",
        "/integrations/version-control",
        ["integrations-version-control"],
        "integration_version_control",
    ),
    # Monitoring integrations
    (
        "api.integration_monitoring",
        "/integrations/monitoring",
        ["integrations-monitoring"],
        "integration_monitoring",
    ),
    # GitHub-specific integrations
    (
        "api.integration_github",
        "/integrations/github",
        ["integrations-github"],
        "integration_github",
    ),
    # Microsoft 365 (Outlook mail) integrations (#13710)
    (
        "api.integration_microsoft365",
        "/integrations/microsoft365",
        ["integrations-microsoft365"],
        "integration_microsoft365",
    ),
    # Telegram bot integration is registered in core_routers (MVA-2074); do NOT
    # add it here too — duplicate include_router double-mounts /telegram/* routes
    # and OpenAPI operations (GH#9006).
    # WhatsApp Business API channel (GH#9007)
    (
        "api.whatsapp",
        "",  # No prefix - endpoints are /whatsapp/webhook and /whatsapp/config
        ["whatsapp"],
        "whatsapp",
    ),
    # Env-held provider keys -> vault, behind an approval (#22614). Admin-gated at the router; lives here, not in
    # core_routers.py, which is at its size ceiling.
    (
        "api.admin_provider_key_migration",
        "",
        ["admin", "provider-keys"],
        "admin_provider_key_migration",
    ),
]


def load_integration_routers() -> List[Tuple]:
    """
    Dynamically load integration API routers with graceful fallback.

    Issue #4203: Refactored to use data-driven configuration pattern.
    Consolidates all integration_* routers into a dedicated module.

    These routers provide integrations with external services and platforms:
    - Cloud providers (AWS, Azure, GCP)
    - CI/CD systems (GitHub Actions, Jenkins, GitLab CI)
    - Databases (SQL, NoSQL)
    - Project management tools (Jira, Asana, Linear)
    - Communication platforms (Slack, Teams, Discord)
    - Version control (GitHub, GitLab, Bitbucket)
    - Monitoring and observability (Prometheus, Datadog)

    Returns:
        list: List of tuples in format (router, prefix, tags, name)
              Only includes routers that successfully imported.
    """
    return load_router_group("integration", INTEGRATION_ROUTER_CONFIGS)
