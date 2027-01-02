# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Import entity helpers for :class:`~llc.services.portability.PortabilityService`.

Split out of ``portability.py`` (#19643) so each module stays under the file-size
ceiling. Pure move: reporting-line linking, secret resolution and the goal,
project and work-item inserts. ``_import_agent`` stays on the service.
"""

import functools
import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from llc.models.enums import UNDISPATCHABLE_AGENT_STATUSES, LLCAgentStatus
from llc.models.goal import LLCGoal
from llc.services.controls_heartbeat import NEVER_SCHEDULED_STATUSES
from llc.services.work_item_import import (
    _moment_of,
    create_project,
    create_work_item,
    import_template_work,
    import_work_items,
    merge_report,
    select_items,
)

logger = get_logger(__name__)

_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")

# ``assigned`` and ``in_sprint`` describe work in the source company. Sprints are not imported and nothing
# here clears either value, so such an agent arrives ``available``, as does an unknown or missing status.
_IMPORTED_STATUSES = frozenset(s.value for s in LLCAgentStatus) - {
    LLCAgentStatus.ASSIGNED.value,
    LLCAgentStatus.IN_SPRINT.value,
}


def imported_lifecycle(agent: Dict[str, Any]) -> Dict[str, Any]:
    """The lifecycle columns an imported agent is inserted with (#14834).

    A stop stays a stop. ``pre_pause_status`` is kept only as a value ``resume_agent`` can restore. A paused
    agent keeps its heartbeat setting, as ``pause_agent`` leaves it: the dispatch gate refuses on the status,
    and resuming brings the schedule back. ``inactive`` and ``terminated`` arrive with the heartbeat off.
    """
    status = str(agent.get("status"))
    if status not in _IMPORTED_STATUSES:
        status = LLCAgentStatus.AVAILABLE.value
    stopped = status in UNDISPATCHABLE_AGENT_STATUSES
    before = str(agent.get("pre_pause_status"))
    restorable = _IMPORTED_STATUSES - {LLCAgentStatus.PAUSED.value, LLCAgentStatus.TERMINATED.value}
    return {
        "status": status,
        "pause_reason": agent.get("pause_reason") if stopped else None,
        "paused_at": _moment_of(agent.get("paused_at"), {})[0] if stopped else None,
        "pre_pause_status": before if status == LLCAgentStatus.PAUSED.value and before in restorable else None,
        "heartbeat_enabled": status not in NEVER_SCHEDULED_STATUSES and agent.get("heartbeat_enabled", False),
    }


@dataclass
class ImportRun:
    """What one ``execute_import`` has created, skipped and warned about so far."""

    created_entities: Dict[str, Any] = field(
        default_factory=lambda: {"agents": [], "goals": [], "projects": [], "work_items": []}
    )
    skipped: Dict[str, List[str]] = field(default_factory=lambda: {"agents": [], "goals": [], "work_items": []})
    warnings: List[str] = field(default_factory=list)
    # Reporting lines the import could not honour because the manager was not created (#14811).
    # Structured rather than folded into `warnings`: those are server-composed English f-strings
    # the UI cannot translate, and this has to be renderable in every shipped locale.
    dropped_links: List[Dict[str, str]] = field(default_factory=list)
    # Template agent_id -> the agent id that actually landed.
    landed: Dict[str, str] = field(default_factory=dict)

    def result(self, company_id: uuid.UUID, skipped_items: Any) -> Dict[str, Any]:
        """The import's response body."""
        return {
            "company_id": str(company_id),
            "created_entities": self.created_entities,
            "skipped": self.skipped,
            "dropped_reporting_lines": self.dropped_links,
            "skipped_work_items": skipped_items,
            "warnings": self.warnings,
        }


class PortabilityImportMixin:
    """Reporting lines, secrets and entity inserts; mixed into ``PortabilityService``."""

    session: AsyncSession

    if TYPE_CHECKING:  # declared by ``PortabilityService``; named here so the mixin type-checks alone

        async def _import_agent(
            self,
            agent: Dict[str, Any],
            company_id: uuid.UUID,
            secret_mapping: Dict[str, str],
            warnings: List[str],
            agent_id_map: Optional[Dict[str, str]] = None,
        ) -> Optional[str]: ...

    async def _import_agents(
        self,
        template: Dict[str, Any],
        company_id: uuid.UUID,
        secret_mapping: Dict[str, str],
        agent_id_map: Dict[str, str],
        run: ImportRun,
    ) -> None:
        """Insert the template's agents. `reports_to` is deliberately NOT resolved here.

        *agent_id_map* is pre-minted (``mint_agent_ids``) so reports_to can be remapped before any INSERT,
        the source's default CEO node keeping the ``ceo-<id>`` convention (#19588).

        Which agents land is decided in this loop (an existing name in the target company, an adapter
        that cannot run on this host, or a duplicate name inside the template itself), while the
        pre-minted map was built before any of those decisions. Resolving against the map inline
        wrote a pre-minted UUID for a row that was never created (#14811).
        """
        for agent in template.get("agents", []):
            agent_id = await self._import_agent(agent, company_id, secret_mapping, run.warnings, agent_id_map)
            if not agent_id:
                run.skipped["agents"].append(agent.get("name", ""))
                continue
            run.created_entities["agents"].append(agent_id)
            if agent.get("agent_id"):
                run.landed[str(agent["agent_id"])] = agent_id

    async def _import_goals(self, template: Dict[str, Any], company_id: uuid.UUID, run: ImportRun) -> None:
        """Insert the template's goals, naming the ones skipped."""
        for goal in template.get("goals", []):
            goal_id = await self._import_goal(goal, company_id)
            if goal_id:
                run.created_entities["goals"].append(str(goal_id))
            else:
                run.skipped["goals"].append(goal.get("title", ""))

    async def _link_reporting_lines(
        self,
        agents_list: List[Dict[str, Any]],
        landed: Dict[str, str],
        dropped_links: List[Dict[str, str]],
        company_id: Any,
    ) -> None:
        """Attach reports_to for agents whose manager was actually inserted (#14811).

        Runs inside execute_import's savepoint, so a failure here rolls the whole
        import back with everything else.

        A manager that was skipped leaves its subordinate as a root rather than
        pointing at a row that does not exist. That is not a silent downgrade:
        the unresolvable edge is recorded in `dropped_links` and returned to the
        caller. The alternative — keeping the pointer — made the subordinate
        vanish from the org tree entirely, because that tree matches children by
        agent_id and roots by a NULL reports_to, so an agent referencing a
        nonexistent manager is neither.
        """
        names_by_source_id = {str(a["agent_id"]): a.get("name", "") for a in agents_list if a.get("agent_id")}

        for agent in agents_list:
            source_id = str(agent.get("agent_id") or "")
            manager_source_id = str(agent.get("reports_to") or "")
            if not source_id or not manager_source_id or source_id not in landed:
                continue

            manager_dest_id = landed.get(manager_source_id)
            if manager_dest_id is None:
                dropped_links.append(
                    {
                        "agent_name": agent.get("name", ""),
                        "agent_id": landed[source_id],
                        "manager_name": names_by_source_id.get(manager_source_id, ""),
                        "manager_source_agent_id": manager_source_id,
                    }
                )
                continue

            # Scoped by company as well as agent_id. `agent_id` carries a
            # table-wide UNIQUE constraint today, so the company clause is
            # redundant — but that constraint is declared in a migration three
            # files away, and if it ever became per-company (the natural change
            # when two tenants want the same agent slug) this UPDATE would
            # silently start crossing tenants. Every sibling query on this table
            # scopes by company_id; this one was the outlier.
            await self.session.execute(
                text(
                    "UPDATE agent_org_nodes SET reports_to = :mgr " "WHERE agent_id = :aid AND company_id = :cid"
                ).bindparams(mgr=manager_dest_id, aid=landed[source_id], cid=company_id)
            )

    def _resolve_secrets(
        self,
        config: Any,
        secret_mapping: Dict[str, str],
        agent_name: str,
        warnings: List[str],
    ) -> Any:
        """Replace {{SECRET_NAME}} placeholders in config by walking the structure.

        Operates on the decoded Python object (not the JSON string) to prevent
        injection when secret values contain quote characters.
        """
        unresolved: set[str] = set()

        def _walk(node: Any) -> Any:
            if isinstance(node, str):

                def _replace(m: re.Match) -> str:
                    key = m.group(1)
                    if key in secret_mapping:
                        return secret_mapping[key]
                    unresolved.add(key)
                    return m.group(0)

                return _PLACEHOLDER_RE.sub(_replace, node)
            if isinstance(node, dict):
                return {k: _walk(v) for k, v in node.items()}
            if isinstance(node, list):
                return [_walk(v) for v in node]
            return node

        result = _walk(config)
        if unresolved:
            warnings.append(f"Agent {agent_name!r}: unresolved secret placeholders {sorted(unresolved)}")
        return result

    async def _import_goal(self, goal: Dict[str, Any], company_id: uuid.UUID) -> Optional[uuid.UUID]:
        title = goal.get("title", "")
        existing = await self._goal_titles_exist([title], company_id)
        if existing:
            return None

        new_id = uuid.uuid4()
        obj = LLCGoal(
            id=new_id,
            company_id=str(company_id),
            title=title,
            description=goal.get("description"),
            level=goal.get("level", "objective"),
            status=goal.get("status", "draft"),
            owner_agent_id=None,
            due_date=None,
        )
        self.session.add(obj)
        await self.session.flush()
        return new_id

    async def _import_project(self, project: Dict[str, Any], company_id: uuid.UUID) -> Optional[uuid.UUID]:
        return await create_project(self.session, project, company_id)

    async def _import_work_item(
        self,
        item: Dict[str, Any],
        company_id: uuid.UUID,
        project_id: Optional[str],
        parent_id: Optional[str] = None,
        *,
        actor_user_id: Optional[str] = None,
    ) -> Optional[uuid.UUID]:
        return await create_work_item(
            self.session, item, company_id, project_id, parent_id, actor_user_id=actor_user_id
        )

    async def _import_seed_items(
        self,
        template: Dict[str, Any],
        company_id: uuid.UUID,
        project_ids: Dict[str, str],
        created_entities: Dict[str, Any],
        skipped: Dict[str, Any],
        warnings: List[str],
    ) -> List[Dict[str, Any]]:
        """The work items only, into already-imported projects; every skip is reported with a reason code."""
        report = await import_work_items(select_items(template), company_id, project_ids, self._import_work_item)
        return merge_report(report, created_entities, skipped, warnings)

    async def _import_work(
        self,
        template: Dict[str, Any],
        company_id: uuid.UUID,
        run: ImportRun,
        actor_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Projects then work items, through the one shared import (#20472); returns the structured skips.

        ``run.landed`` (source agent slug -> landed slug) lets an item's assignee follow its agent (#21345).
        *actor_user_id*, the user who ran the import, is bound per call, so no state leaks between imports.
        """
        create_item = functools.partial(self._import_work_item, actor_user_id=actor_user_id)
        return await import_template_work(
            self.session, template, company_id, run.created_entities, run.skipped, run.warnings, create_item, run.landed
        )

    async def _goal_titles_exist(self, titles: List[str], company_id: uuid.UUID) -> List[str]:
        if not titles:
            return []
        q = select(LLCGoal.title).where(LLCGoal.title.in_(titles), LLCGoal.company_id == str(company_id))
        result = await self.session.execute(q)
        return [r[0] for r in result]
