# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""LLC API router (GH#8251)."""

from fastapi import APIRouter

from .activity import router as activity_router
from .adapters import router as adapters_router
from .agent_api import router as agent_router
from .agent_hires import router as agent_hires_router
from .agent_wiki import router as agent_wiki_router
from .agents import router as agents_router
from .ai_lines import router as ai_lines_router
from .api_keys import router as api_keys_router
from .approvals import router as approvals_router
from .backlog import router as backlog_router
from .boards import router as boards_router
from .budget import cost_events_router, costs_by_model_router
from .budget import router as budget_router
from .companies import router as companies_router
from .company_ceo import router as company_ceo_router
from .company_members import router as company_members_router
from .company_os import router as company_os_router
from .company_os_plan_edit import router as company_os_plan_edit_router
from .company_os_plans import router as company_os_plans_router
from .company_os_skills import router as company_os_skills_router
from .company_teams import router as company_teams_router
from .contacts import router as contacts_router
from .context import router as context_router
from .controls import router as controls_router
from .costs import router as costs_router
from .decisions import router as decisions_router
from .findings import router as findings_router
from .github_webhooks import router as github_webhooks_router
from .goals import router as goals_router
from .health import router as health_router
from .labels import router as labels_router
from .portability import router as portability_router
from .project_backfill import router as project_backfill_router
from .project_grants import router as project_grants_router
from .project_team import router as project_team_router
from .replay import router as replay_router
from .reporting_lines import router as reporting_lines_router
from .review_gate_policies import router as review_gate_router
from .roles import router as roles_router
from .routines import router as routines_router
from .runs import heartbeat_runs_router
from .runs import router as runs_router
from .secrets import router as secrets_router
from .sprints import router as sprints_router
from .templates import router as templates_router
from .tools import router as tools_router
from .work_item_comments import router as work_item_comments_router
from .work_item_hierarchy_routes import router as work_item_hierarchy_router
from .work_item_relations_routes import router as work_item_relations_router
from .work_items import router as work_items_router
from .workflows import router as workflows_router

# All LLC routes are Postgres-backed, which AutoBot always provides (#10636);
# single_user mode is retired, so no availability gate is needed (#10202).
router = APIRouter(prefix="/llc", tags=["llc"])
router.include_router(activity_router)
router.include_router(boards_router)
router.include_router(adapters_router)
router.include_router(ai_lines_router)
router.include_router(project_backfill_router)
router.include_router(approvals_router)
router.include_router(backlog_router)
router.include_router(budget_router)
router.include_router(cost_events_router)
router.include_router(costs_by_model_router)
router.include_router(companies_router)
router.include_router(company_members_router)
router.include_router(company_teams_router)
router.include_router(company_ceo_router)
router.include_router(contacts_router)
router.include_router(agent_hires_router)
router.include_router(goals_router)
router.include_router(health_router)
router.include_router(secrets_router)
router.include_router(findings_router)
router.include_router(roles_router)
router.include_router(tools_router)
router.include_router(sprints_router)
router.include_router(project_team_router)
router.include_router(project_grants_router)
# Before work_items_router: its /{work_item_id} would swallow the literal hierarchy-* paths (#20936).
router.include_router(work_item_hierarchy_router)
router.include_router(work_items_router)
router.include_router(work_item_comments_router)
router.include_router(work_item_relations_router)
router.include_router(github_webhooks_router)
router.include_router(api_keys_router)
router.include_router(agent_router)
router.include_router(agents_router)
router.include_router(agent_wiki_router)
router.include_router(runs_router)
router.include_router(heartbeat_runs_router)
router.include_router(replay_router)
router.include_router(reporting_lines_router)
router.include_router(decisions_router)
router.include_router(routines_router)
router.include_router(portability_router)
router.include_router(review_gate_router)
router.include_router(context_router)
router.include_router(controls_router)
router.include_router(labels_router)
router.include_router(templates_router)
router.include_router(costs_router)
router.include_router(workflows_router)
router.include_router(company_os_router)
router.include_router(company_os_plans_router)
router.include_router(company_os_plan_edit_router)
router.include_router(company_os_skills_router)


@router.get("/health")
async def health() -> dict:
    return {"status": "ok", "module": "llc"}
