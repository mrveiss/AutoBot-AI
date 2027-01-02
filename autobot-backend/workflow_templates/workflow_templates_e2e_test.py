#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The workflow templates system, asserted on its own results (#23563)."""

import sys

import aiohttp
import pytest

from autobot_shared.ssot_config import config

sys.path.append(config.project_root)

from autobot_types import TaskComplexity
from tests.test_helpers import live_auth_headers, live_backend_url
from workflow_templates import WorkflowTemplateCategory, workflow_template_manager

SECURITY_TEMPLATES = ["network_security_scan", "vulnerability_assessment", "security_audit"]
RESEARCH_TEMPLATES = ["comprehensive_research", "competitive_analysis", "technology_research"]
ADMIN_TEMPLATES = ["system_health_check", "performance_optimization", "backup_and_recovery"]


async def test_template_management():
    """Listing, category filtering, search and lookup agree with each other."""
    all_templates = workflow_template_manager.list_templates()
    assert all_templates, "no workflow templates are registered"
    ids = {t.id for t in all_templates}

    security = workflow_template_manager.list_templates(category=WorkflowTemplateCategory.SECURITY)
    assert security and {t.id for t in security} <= ids
    assert all(t.category == WorkflowTemplateCategory.SECURITY for t in security)

    assert workflow_template_manager.search_templates("network"), "searching 'network' found nothing"
    assert workflow_template_manager.search_templates("security"), "searching 'security' found nothing"

    template = workflow_template_manager.get_template("network_security_scan")
    assert template is not None, "network_security_scan is not registered"
    assert template.steps and template.agents_involved and template.variables


async def test_template_creation():
    """A workflow built from a template carries its steps, and a variable set is checked against the template."""
    basic = workflow_template_manager.create_workflow_from_template("comprehensive_research")
    assert basic, "no workflow was created from comprehensive_research"
    assert basic["steps"] and basic["template_name"]

    variables = {"target": "192.168.1.0/24", "scan_type": "comprehensive"}
    scan = workflow_template_manager.create_workflow_from_template("network_security_scan", variables)
    assert scan, "no workflow was created from network_security_scan"
    assert scan["steps"]

    valid = workflow_template_manager.validate_template_variables(
        "network_security_scan", {"target": "10.0.0.1", "scan_type": "basic"}
    )
    assert valid["valid"] is True
    invalid = workflow_template_manager.validate_template_variables("network_security_scan", {"target": "10.0.0.1"})
    assert invalid["valid"] is False
    assert "scan_type" in invalid["missing_variables"]


async def test_template_categories():
    """Every template belongs to one category, and the complexity and tag filters return only matches."""
    registered = workflow_template_manager.list_templates()
    total = len(registered)
    per_category = sum(
        len(workflow_template_manager.list_templates(category=category)) for category in WorkflowTemplateCategory
    )
    assert per_category == total, f"categories hold {per_category} templates, the registry {total}"

    for complexity in TaskComplexity:
        matches = workflow_template_manager.get_templates_by_complexity(complexity)
        expected = sorted(t.id for t in registered if t.complexity == complexity)
        assert sorted(t.id for t in matches) == expected, f"wrong templates for {complexity.value}"

    tagged = workflow_template_manager.list_templates(tags=["security"])
    assert tagged, "no template carries the security tag"
    assert all("security" in t.tags for t in tagged)


@pytest.mark.parametrize("template_id", SECURITY_TEMPLATES + RESEARCH_TEMPLATES + ADMIN_TEMPLATES)
async def test_specific_templates(template_id):
    """Each shipped template exists and defines steps and agents."""
    template = workflow_template_manager.get_template(template_id)
    assert template is not None, f"template {template_id} is not registered"
    assert template.steps, f"{template_id} has no steps"
    assert template.agents_involved, f"{template_id} names no agents"
    assert template.estimated_duration_minutes > 0


@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/templates/templates",
        "/api/templates/templates/categories",
        "/api/templates/templates/stats",
        "/api/templates/templates/network_security_scan",
    ],
)
async def test_template_api_integration(endpoint):
    """Each template endpoint answers 200."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.get(live_backend_url() + endpoint) as response:
            assert response.status == 200, f"{endpoint} answered {response.status}"
            await response.json()
