# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC Board instant controls service (GH#8256 — FR-GOV-05).

Provides synchronous pause/resume/terminate for agents, sprints, and company.
Every action is recorded in llc_activity_log and (where relevant) sets a
Redis flag that the heartbeat scheduler checks before firing.

Redis keys:
  llc:company:{company_id}:paused       — SETEX, TTL unlimited (DEL on resume)
  llc:agent:{agent_id}:paused           — SET, no TTL (DEL on resume/terminate)
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.redis_client import get_async_redis_client

from ..exceptions import PublicMessageMixin
from ..models.enums import ActivityEventType, LLCAgentStatus
from .activity_log import LLCActivityLogService
from .agent_reference import agent_reference
from .capability_index import remove_after_commit
from .company import CompanyNotFoundError
from .controls_errors import (  # noqa: F401 -- re-exported
    AgentNotFoundError,
    AgentNotResumableError,
    AgentNotSchedulableError,
)
from .controls_heartbeat import NEVER_SCHEDULED_STATUSES, HeartbeatControlsMixin  # noqa: F401 -- re-exported

logger = logging.getLogger(__name__)

_COMPANY_PAUSED_KEY = "llc:company:{company_id}:paused"
_AGENT_PAUSED_KEY = "llc:agent:{agent_id}:paused"


class SprintNotFoundError(Exception):
    pass


class AgentNotPausableError(PublicMessageMixin, Exception):
    """Pausing an agent in a terminal status (terminated): the transition is refused before any write (#21056)."""

    def __init__(self, agent_id: str, status: str) -> None:
        super().__init__(f"Agent {agent_id} is {status}; it cannot be paused")
        self.status = status


class ControlsService(HeartbeatControlsMixin):
    """Board instant controls — FR-GOV-05.

    All methods are synchronous from the caller's perspective: the state change
    is committed before the method returns. Redis flags are best-effort (failures
    are logged, not raised) because the DB state is authoritative.
    A flag follows the activity write, so a failed write leaves no flag behind (#20150).
    """

    def __init__(self, activity_log: Optional[LLCActivityLogService] = None) -> None:
        self._activity_log = activity_log or LLCActivityLogService()

    # ------------------------------------------------------------------
    # Agent controls
    # ------------------------------------------------------------------

    async def pause_agent(
        self,
        session: AsyncSession,
        company_id: str,
        agent_id: str,
        actor_user_id: Optional[str] = None,
        reason: Optional[str] = None,
        actor_type: str = "user",
    ) -> dict:
        """Set agent status=paused and set the Redis pause flag (#21056).

        ``actor_type="system"`` with ``actor_user_id=None`` records a system pause (GH#10218). An already-paused
        agent keeps its first pause and the repeat is logged as ``CONTROL_AGENT_PAUSE_REPEATED``; a terminated
        agent raises :class:`AgentNotPausableError` before anything is written.
        """
        paused = await self._pause_row(session, company_id, agent_id, reason)
        if paused is None:
            return await self._repeat_or_refuse(session, company_id, agent_id, actor_user_id, reason, actor_type)
        return await self._record_pause(session, company_id, agent_id, paused, actor_user_id, reason, actor_type)

    async def _record_pause(
        self,
        session: AsyncSession,
        company_id: str,
        agent_id: str,
        paused: tuple,
        actor_user_id: Optional[str],
        reason: Optional[str],
        actor_type: str,
    ) -> dict:
        """Write the pause activity row for a conditional UPDATE that matched, then set the Redis flag."""
        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type=actor_type,
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_AGENT_PAUSED,
            entity_type="agent",
            entity_id=str(paused[1]),
            before={"status": paused[0]},
            after={"status": LLCAgentStatus.PAUSED.value, "pause_reason": reason},
        )
        await self._set_redis_flag(_AGENT_PAUSED_KEY.format(agent_id=agent_id), "1")
        return {"agent_id": agent_id, "status": LLCAgentStatus.PAUSED.value, "pause_reason": reason}

    async def auto_pause_agent(self, session: AsyncSession, company_id: str, agent_id: str, reason: str) -> bool:
        """System pause on a run outcome (quota); False when the agent is terminated, so the outcome is still saved."""
        try:
            await self.pause_agent(
                session, company_id, agent_id, actor_user_id=None, reason=reason, actor_type="system"
            )
        except AgentNotPausableError as refused:
            logger.warning("Agent %s not auto-paused (%s): %s", agent_id, reason, refused)
            return False
        return True

    async def _pause_row(
        self, session: AsyncSession, company_id: str, agent_id: str, reason: Optional[str]
    ) -> Optional[tuple]:
        """Pause the row in ONE conditional UPDATE; return ``(status it had, node id)``, or None if it did not match.

        ``pre_pause_status = status`` reads the row's own value inside the statement, and the
        ``NOT IN`` guard is re-evaluated after any competing writer commits, so a concurrent terminate or
        a concurrent first pause cannot be overwritten (#21056, #21190).
        """
        result = await session.execute(
            text(
                "UPDATE agent_org_nodes"
                " SET status = :paused, pause_reason = :reason, paused_at = :now, pre_pause_status = status"
                " WHERE company_id = :company_id AND agent_id = :agent_id"
                " AND status NOT IN (:paused, :terminated)"
                " RETURNING pre_pause_status, id"
            ),
            {
                "paused": LLCAgentStatus.PAUSED.value,
                "terminated": LLCAgentStatus.TERMINATED.value,
                "reason": reason,
                "now": datetime.now(tz=timezone.utc),
                "company_id": company_id,
                "agent_id": agent_id,
            },
        )
        row = result.fetchone()
        return (row[0], row[1]) if row else None

    async def _repeat_or_refuse(
        self,
        session: AsyncSession,
        company_id: str,
        agent_id: str,
        actor_user_id: Optional[str],
        reason: Optional[str],
        actor_type: str,
    ) -> dict:
        """The conditional pause matched no row: re-read it and log a repeat, or refuse. Writes nothing on refusal."""
        row = await self._require_agent_row(session, company_id, agent_id)
        if row["status"] not in (LLCAgentStatus.PAUSED.value, LLCAgentStatus.TERMINATED.value):
            # A resume committed between the failed UPDATE and this re-read: the agent is pausable, so retry once.
            paused = await self._pause_row(session, company_id, agent_id, reason)
            if paused is not None:
                return await self._record_pause(
                    session, company_id, agent_id, paused, actor_user_id, reason, actor_type
                )
            row = await self._require_agent_row(session, company_id, agent_id)
        if row["status"] != LLCAgentStatus.PAUSED.value:
            raise AgentNotPausableError(await agent_reference(session, company_id, agent_id), row["status"])
        return await self._repeat_pause(session, company_id, agent_id, row, actor_user_id, reason, actor_type)

    async def _repeat_pause(
        self,
        session: AsyncSession,
        company_id: str,
        agent_id: str,
        row: dict,
        actor_user_id: Optional[str],
        reason: Optional[str],
        actor_type: str,
    ) -> dict:
        """A pause request for an already-paused agent: keep the first pause, log the repeat (#21056)."""
        state = {"status": LLCAgentStatus.PAUSED.value, "pause_reason": row["pause_reason"]}
        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type=actor_type,
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_AGENT_PAUSE_REPEATED,
            entity_type="agent",
            entity_id=str(row["id"]),
            before=state,
            after=state,
            metadata={"repeated_pause": "noop", "requested_reason": reason, "requested_actor_type": actor_type},
        )
        await self._set_redis_flag(_AGENT_PAUSED_KEY.format(agent_id=agent_id), "1")
        return {"agent_id": agent_id, **state, "already_paused": True}

    async def resume_agent(
        self,
        session: AsyncSession,
        company_id: str,
        agent_id: str,
        actor_user_id: str,
    ) -> dict:
        """Clear agent pause, re-enable heartbeat; a terminated agent raises :class:`AgentNotResumableError`."""
        row = await self._get_agent_row(session, company_id, agent_id)
        if row is None:
            raise AgentNotFoundError(agent_id)
        before_status = row["status"]

        restore_status = (
            LLCAgentStatus(row["pre_pause_status"]).value
            if row.get("pre_pause_status")
            else LLCAgentStatus.AVAILABLE.value
        )

        if not await self._resume_row(session, company_id, agent_id, restore_status):
            stopped = await self._require_agent_row(session, company_id, agent_id)
            raise AgentNotResumableError(await agent_reference(session, company_id, agent_id), stopped["status"])

        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type="user",
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_AGENT_RESUMED,
            entity_type="agent",
            entity_id=str(row["id"]),
            before={"status": before_status},
            after={"status": restore_status},
        )

        await self._del_redis_flag(_AGENT_PAUSED_KEY.format(agent_id=agent_id))

        return {"agent_id": agent_id, "status": restore_status}

    async def _resume_row(self, session: AsyncSession, company_id: str, agent_id: str, status: str) -> bool:
        """Give the row *status* unless it is terminated, in ONE statement: a concurrent terminate stays (#24127)."""
        result = await session.execute(
            text(
                "UPDATE agent_org_nodes"
                " SET status = :status, pause_reason = NULL, paused_at = NULL,"
                " pre_pause_status = NULL"
                " WHERE company_id = :company_id AND agent_id = :agent_id"
                " AND status <> :terminated"
                " RETURNING id"
            ),
            {
                "status": status,
                "terminated": LLCAgentStatus.TERMINATED.value,
                "company_id": company_id,
                "agent_id": agent_id,
            },
        )
        return result.fetchone() is not None

    async def terminate_agent(
        self,
        session: AsyncSession,
        company_id: str,
        agent_id: str,
        actor_user_id: str,
        reason: Optional[str] = None,
    ) -> dict:
        """Set agent status=terminated — no recovery path."""
        row = await self._get_agent_row(session, company_id, agent_id)
        if row is None:
            raise AgentNotFoundError(agent_id)
        before_status = row["status"]

        await session.execute(
            text(
                "UPDATE agent_org_nodes SET status = :status, pause_reason = :reason,"
                " paused_at = :now"
                " WHERE company_id = :company_id AND agent_id = :agent_id"
            ),
            {
                "status": LLCAgentStatus.TERMINATED.value,
                "reason": reason,
                "now": datetime.now(tz=timezone.utc),
                "company_id": company_id,
                "agent_id": agent_id,
            },
        )

        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type="user",
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_AGENT_TERMINATED,
            entity_type="agent",
            entity_id=str(row["id"]),
            before={"status": before_status},
            after={"status": LLCAgentStatus.TERMINATED.value, "reason": reason},
        )

        remove_after_commit(session, agent_id, company_id)

        # Terminated agents also get the Redis pause flag so heartbeat skips them
        await self._set_redis_flag(_AGENT_PAUSED_KEY.format(agent_id=agent_id), "terminated")

        return {"agent_id": agent_id, "status": LLCAgentStatus.TERMINATED.value}

    # ------------------------------------------------------------------
    # Sprint controls
    # ------------------------------------------------------------------

    async def pause_sprint(
        self,
        session: AsyncSession,
        company_id: str,
        sprint_id: str,
        actor_user_id: str,
        reason: Optional[str] = None,
    ) -> dict:
        """Pause all agents with active work items in this sprint."""
        sprint = await self._get_sprint(session, company_id, sprint_id)
        if sprint is None:
            raise SprintNotFoundError(sprint_id)

        agent_ids = await self._agents_in_sprint(session, company_id, sprint_id)

        paused_ids, skipped_ids = await self._pause_sprint_agents(
            session, company_id, sprint_id, agent_ids, actor_user_id
        )

        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type="user",
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_SPRINT_PAUSED,
            entity_type="sprint",
            entity_id=sprint_id,
            after={"reason": reason, "agents_paused": len(paused_ids), "agents_skipped": skipped_ids},
        )

        return {"sprint_id": sprint_id, "agents_paused": len(paused_ids), "agents_skipped": skipped_ids}

    async def _pause_sprint_agents(
        self, session: AsyncSession, company_id: str, sprint_id: str, agent_ids: list, actor_user_id: str
    ) -> tuple:
        """Pause each sprint agent; return ``(paused ids, skipped ids)`` — skipped are those refused as terminated."""
        paused_ids: list = []
        skipped_ids: list = []
        for agent_id in agent_ids:
            try:
                await self.pause_agent(
                    session, company_id, str(agent_id), actor_user_id, reason=f"sprint_pause:{sprint_id}"
                )
                paused_ids.append(str(agent_id))
            except AgentNotPausableError:
                logger.info("Sprint %s pause skipped terminated agent %s", sprint_id, agent_id)
                skipped_ids.append(str(agent_id))
        return paused_ids, skipped_ids

    async def resume_sprint(
        self,
        session: AsyncSession,
        company_id: str,
        sprint_id: str,
        actor_user_id: str,
    ) -> dict:
        """Resume all agents paused due to this sprint's pause."""
        sprint = await self._get_sprint(session, company_id, sprint_id)
        if sprint is None:
            raise SprintNotFoundError(sprint_id)

        resumed = await self._resume_paused_agents(session, company_id, sprint_id, actor_user_id)
        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type="user",
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_SPRINT_RESUMED,
            entity_type="sprint",
            entity_id=sprint_id,
            after={"agents_resumed": resumed},
        )

        return {"sprint_id": sprint_id, "agents_resumed": resumed}

    async def _resume_paused_agents(
        self, session: AsyncSession, company_id: str, sprint_id: str, actor_user_id: str
    ) -> int:
        """Resume the agents the sprint paused; how many. One terminated meanwhile is skipped (#24127)."""
        resumed = 0
        for agent_id in await self._paused_agents_in_sprint(session, company_id, sprint_id):
            try:
                await self.resume_agent(session, company_id, str(agent_id), actor_user_id)
                resumed += 1
            except AgentNotResumableError:
                logger.info("Sprint %s resume skipped terminated agent %s", sprint_id, agent_id)
        return resumed

    # ------------------------------------------------------------------
    # Company-wide controls
    # ------------------------------------------------------------------

    async def pause_company(
        self,
        session: AsyncSession,
        company_id: str,
        actor_user_id: str,
        reason: Optional[str] = None,
    ) -> dict:
        """Set company-wide Redis pause flag — blocks all new heartbeat runs."""
        if await self._get_company_row(session, company_id) is None:
            raise CompanyNotFoundError(company_id)
        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type="user",
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_COMPANY_PAUSED,
            entity_type="company",
            entity_id=company_id,
            after={"reason": reason},
        )

        await self._set_redis_flag(_COMPANY_PAUSED_KEY.format(company_id=company_id), reason or "1")

        return {"company_id": company_id, "paused": True}

    async def resume_company(
        self,
        session: AsyncSession,
        company_id: str,
        actor_user_id: str,
    ) -> dict:
        """Lift company-wide pause flag."""
        if await self._get_company_row(session, company_id) is None:
            raise CompanyNotFoundError(company_id)
        await self._activity_log.record(
            session=session,
            company_id=company_id,
            actor_type="user",
            actor_id=actor_user_id,
            event_type=ActivityEventType.CONTROL_COMPANY_RESUMED,
            entity_type="company",
            entity_id=company_id,
            after={"paused": False},
        )

        await self._del_redis_flag(_COMPANY_PAUSED_KEY.format(company_id=company_id))

        return {"company_id": company_id, "paused": False}

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _get_agent_row(self, session: AsyncSession, company_id: str, agent_id: str) -> Optional[dict]:
        result = await session.execute(
            text(
                "SELECT status, pre_pause_status, pause_reason, id FROM agent_org_nodes"
                " WHERE company_id = :company_id AND agent_id = :agent_id LIMIT 1"
            ),
            {"company_id": company_id, "agent_id": agent_id},
        )
        row = result.fetchone()
        return {"status": row[0], "pre_pause_status": row[1], "pause_reason": row[2], "id": row[3]} if row else None

    async def _require_agent_row(self, session: AsyncSession, company_id: str, agent_id: str) -> dict:
        """Read the agent row or raise :class:`AgentNotFoundError`."""
        row = await self._get_agent_row(session, company_id, agent_id)
        if row is None:
            raise AgentNotFoundError(agent_id)
        return row

    async def _get_company_row(self, session: AsyncSession, company_id: str) -> Optional[dict]:
        result = await session.execute(
            # #11675: companies are Organization rows in `organizations`; the
            # legacy `llc_companies` table never existed.
            text("SELECT id FROM organizations WHERE id = :id LIMIT 1"),
            {"id": company_id},
        )
        row = result.fetchone()
        return {"id": str(row[0])} if row else None

    async def _get_sprint(self, session: AsyncSession, company_id: str, sprint_id: str) -> Optional[dict]:
        result = await session.execute(
            text("SELECT id FROM llc_sprints WHERE id = :id AND company_id = :cid LIMIT 1"),
            {"id": sprint_id, "cid": company_id},
        )
        row = result.fetchone()
        return {"id": str(row[0])} if row else None

    async def _agents_in_sprint(self, session: AsyncSession, company_id: str, sprint_id: str) -> list:
        """Agent slugs with in_progress work items in this sprint.

        ``llc_work_items.assignee_agent_id`` holds the AgentOrgNode UUID PK
        (#10032); resolve it to the ``agent_id`` slug that pause_agent keys on.
        """
        result = await session.execute(
            text(
                "SELECT DISTINCT a.agent_id FROM llc_work_items wi"
                " JOIN agent_org_nodes a ON a.id = wi.assignee_agent_id"
                "  AND a.company_id = wi.company_id"
                " WHERE wi.sprint_id = :sprint_id AND wi.company_id = :company_id"
                "  AND wi.status = 'in_progress' AND wi.assignee_agent_id IS NOT NULL"
            ),
            {"sprint_id": sprint_id, "company_id": company_id},
        )
        return [str(row[0]) for row in result.fetchall()]

    async def _paused_agents_in_sprint(self, session: AsyncSession, company_id: str, sprint_id: str) -> list:
        """Agent slugs paused due to this sprint.

        Join on the AgentOrgNode UUID PK (#10032: ``assignee_agent_id`` is the PK,
        NOT the ``agent_id`` slug) and return the slug that resume_agent keys on.
        """
        result = await session.execute(
            text(
                "SELECT DISTINCT a.agent_id FROM llc_work_items wi"
                " JOIN agent_org_nodes a ON a.id = wi.assignee_agent_id"
                "  AND a.company_id = wi.company_id"
                " WHERE wi.sprint_id = :sprint_id AND wi.company_id = :company_id"
                "  AND a.status = 'paused'"
                "  AND a.pause_reason LIKE :prefix"
                "  AND wi.assignee_agent_id IS NOT NULL"
            ),
            {
                "sprint_id": sprint_id,
                "company_id": company_id,
                "prefix": f"sprint_pause:{sprint_id}%",
            },
        )
        return [str(row[0]) for row in result.fetchall()]

    async def _set_redis_flag(self, key: str, value: str) -> None:
        try:
            redis = await get_async_redis_client()
            if redis is None:
                return
            await redis.set(key, value)
        except Exception:
            logger.exception("Failed to set Redis flag %s", key)

    async def _del_redis_flag(self, key: str) -> None:
        try:
            redis = await get_async_redis_client()
            if redis is None:
                return
            await redis.delete(key)
        except Exception:
            logger.exception("Failed to delete Redis flag %s", key)
