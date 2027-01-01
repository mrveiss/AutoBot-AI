# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Designate, resolve and provision a company's CEO (#15770).

The CEO is the middle step of the default reporting chain: anyone with no
explicit line reports to the CEO, the CEO reports to the owners, an owner
terminates the walk (#15763). This service owns that designation.

**Resolution verifies the holder still exists.** A designation whose agent was
deleted is a dangling row, and reporting it as a CEO would put a node in the
chain that nothing can render. :meth:`resolve` returns ``None`` for that case,
exactly as it does for a company with no designation at all, so the walk reports
``NO_CEO`` and the chart still draws. It does **not** promote a nearby node to
fill the gap: an arbitrary promotion is a silent, wrong answer to "who runs this
company", and it is worse than a reported absence because nothing looks broken.
"""

import uuid
from dataclasses import dataclass
from typing import Optional, Union

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.approval_four_eyes import requester_id
from models.agent_org import AgentOrgNode, OrgRole

from ..company_scope import belongs_to_company
from ..models.company_ceo import LLCCompanyCEO
from ..models.enums import ActivityEventType, LLCAgentStatus, RoleHolderType
from ..models.membership import LLCCompanyMembership
from .activity_log import LLCActivityLogService
from .base import LLCServiceBase
from .capability_index import index_after_commit
from .company_os.audit import audit_company_os
from .company_os.errors import CompanyOsError
from .heartbeat_activity import record_heartbeat_set

#: Who acted: a user id (``str`` from a route, ``UUID`` from the move path), or ``None`` for the system.
ActingUser = Optional[Union[str, uuid.UUID]]

#: The holders a company may designate. Mirrors ``_PLACEABLE`` in
#: :mod:`llc.services.reporting_line`: a contact is not a member of the
#: hierarchy, so it cannot hold the position either.
_DESIGNABLE = frozenset({RoleHolderType.USER.value, RoleHolderType.AGENT.value})

#: A provisioned default CEO. ``manager`` is the only ``OrgRole`` denoting
#: authority over other agents; there is no dedicated "ceo" role, and adding one
#: would put the position in two places that can disagree.
DEFAULT_CEO_NAME = "CEO"
DEFAULT_CEO_TITLE = "Chief Executive Officer"
DEFAULT_CEO_ORG_ROLE = OrgRole.MANAGER.value

#: What a default CEO node becomes when its organization stops being a company:
#: migration 20260907_090's ``_DORMANT_STATUS``, the terminal state replay and the
#: budget watchdog already agree on. The node is kept, never deleted -- entities
#: acquire references, and deleting one turns a wrong row into a dangling one.
DORMANT_CEO_STATUS = LLCAgentStatus.INACTIVE.value

#: Why a deleted company's heartbeats were switched off (activity-row metadata).
COMPANY_DELETED_REASON = "company soft-deleted"

#: Why a demotion left the node dormant. ``inactive`` alone does not say: the budget
#: watchdog writes it too, for a node that must stop. A promotion reactivates only a
#: node carrying this reason, so it never undoes a budget stop or a 090 repair.
RETIRED_CEO_REASON = "organization is not a company (#15907)"


def default_ceo_slug(company_id: uuid.UUID) -> str:
    """The agent slug a provisioned CEO gets.

    Derived from the company id because ``agent_org_nodes.agent_id`` is unique
    **globally**, not per company (#15812). A fixed slug would collide on the
    second company that provisioned one.
    """
    return f"ceo-{company_id}"


@dataclass(frozen=True)
class CEOHolder:
    """A resolved CEO: which kind of holder, and which row.

    Structurally identical to ``reporting_line.Holder`` and deliberately not
    imported from it: importing the reporting service here would close a cycle,
    since that module resolves the CEO through this one.
    """

    type: str
    id: uuid.UUID


class CompanyCEOService(LLCServiceBase):
    """Read and write the CEO designation for one company."""

    async def designation(self, session: AsyncSession, company_id: uuid.UUID) -> Optional[LLCCompanyCEO]:
        """The raw designation row, whether or not its holder still exists."""
        result = await session.execute(sa.select(LLCCompanyCEO).where(LLCCompanyCEO.company_id == company_id))
        return result.scalar_one_or_none()

    async def resolve(self, session: AsyncSession, company_id: uuid.UUID) -> Optional[CEOHolder]:
        """The company's CEO, or None when there is none to speak of.

        None covers two distinct states on purpose -- no designation, and a
        designation pointing at a holder that no longer exists. Both mean the
        chain has no middle step, and the caller's answer is the same for both.
        """
        row = await self.designation(session, company_id)
        if row is None or row.holder_id is None:
            return None
        if not await self._holder_exists(session, row):
            return None
        return CEOHolder(type=row.holder_type, id=row.holder_id)

    async def _holder_exists(self, session: AsyncSession, row: LLCCompanyCEO) -> bool:
        """Whether the designated holder is still a member of *this* company.

        Existence alone is not enough. A designation naming a holder from
        another company is not a CEO this company may have, and resolving it
        would let one company's chart walk into another's (CWE-639). The check
        is scoped to ``company_id`` on both sides, so a holder that has left the
        company reads exactly like a deleted one.
        """
        if row.holder_type == RoleHolderType.AGENT.value:
            result = await session.execute(
                sa.select(AgentOrgNode.id).where(
                    AgentOrgNode.id == row.holder_agent_id,
                    AgentOrgNode.company_id == row.company_id,
                )
            )
        else:
            result = await session.execute(
                sa.select(LLCCompanyMembership.id).where(
                    LLCCompanyMembership.user_id == row.holder_user_id,
                    LLCCompanyMembership.company_id == row.company_id,
                )
            )
        return result.scalars().first() is not None

    async def _require_in_company(
        self, session: AsyncSession, company_id: uuid.UUID, holder_type: str, holder_id: uuid.UUID
    ) -> None:
        """Refuse a holder that does not belong to this company (CWE-639).

        Without this, ``set_ceo`` accepts any UUID the caller supplies: an agent
        or a member of another company could be installed at the top of this
        company's chart, and the chain walk would then traverse into a tenant
        the caller has no access to. Checked on write as well as on read --
        rejecting at the boundary is what keeps a bad row out of the table,
        rather than merely declining to render one.
        """
        if holder_type == RoleHolderType.AGENT.value:
            result = await session.execute(
                sa.select(AgentOrgNode.id).where(
                    AgentOrgNode.id == holder_id,
                    AgentOrgNode.company_id == company_id,
                )
            )
        else:
            result = await session.execute(
                sa.select(LLCCompanyMembership.id).where(
                    LLCCompanyMembership.user_id == holder_id,
                    LLCCompanyMembership.company_id == company_id,
                )
            )
        if result.scalars().first() is None:
            raise CompanyOsError(f"{holder_type} {holder_id} is not part of company {company_id}")

    async def _audit(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        event: ActivityEventType,
        entity: tuple[str, uuid.UUID],
        actor_user_id: ActingUser,
        after: dict,
        before: Optional[dict] = None,
    ) -> None:
        """Record a CEO change in the caller's transaction (#20101); no acting user is the system's act."""
        await audit_company_os(
            self.activity_log, session, company_id, event, entity, actor_user_id, before=before, after=after
        )

    async def _write_designation(
        self, session: AsyncSession, company_id: uuid.UUID, holder_type: str, holder_id: uuid.UUID
    ) -> LLCCompanyCEO:
        row = await self.designation(session, company_id)
        if row is None:
            row = LLCCompanyCEO(company_id=company_id, holder_type=holder_type)
            session.add(row)

        row.holder_type = holder_type
        # Clear the other column: leaving a stale id behind produces a row whose
        # `holder_id` is right and whose contents contradict it.
        row.holder_user_id = holder_id if holder_type == RoleHolderType.USER.value else None
        row.holder_agent_id = holder_id if holder_type == RoleHolderType.AGENT.value else None
        await session.flush()
        return row

    async def set_ceo(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        holder_type: str,
        holder_id: uuid.UUID,
        *,
        actor_user_id: ActingUser = None,
    ) -> LLCCompanyCEO:
        """Designate ``holder`` as CEO, replacing any existing designation.

        Replacing rather than adding: the position is single-valued, and the
        unique constraint on ``company_id`` would reject a second row anyway.
        """
        if holder_type not in _DESIGNABLE:
            raise CompanyOsError(f"a {holder_type} cannot hold the CEO position")
        await self._require_in_company(session, company_id, holder_type, holder_id)

        old = await self.designation(session, company_id)
        before = {"holder_type": old.holder_type, "holder_id": str(old.holder_id)} if old is not None else None
        row = await self._write_designation(session, company_id, holder_type, holder_id)
        after = {"holder_type": holder_type, "holder_id": str(holder_id)}
        entity = ("llc_company_ceo", row.id)
        event = ActivityEventType.COMPANY_CEO_SET
        await self._audit(session, company_id, event, entity, actor_user_id, after, before)
        return row

    async def clear(self, session: AsyncSession, company_id: uuid.UUID, *, actor_user_id: ActingUser = None) -> bool:
        """Remove the designation. Returns whether there was one to remove."""
        row = await self.designation(session, company_id)
        if row is None:
            return False
        after = {"holder_type": row.holder_type, "holder_id": str(row.holder_id)}
        await session.delete(row)
        await session.flush()
        entity = ("llc_company_ceo", row.id)
        await self._audit(session, company_id, ActivityEventType.COMPANY_CEO_CLEARED, entity, actor_user_id, after)
        return True

    async def sync_with_parent(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        parent_org_id: Optional[uuid.UUID],
        *,
        actor_user_id: ActingUser = None,
    ) -> None:
        """Make the CEO follow the organization's position in the tree (#15907).

        A top-level organization is a company and has a CEO; a sub-organization is
        not one and has none (migration 20260907_090, #15892). This is the single
        place creation and every re-parent decide it, so the two cannot diverge.
        Runs in the caller's transaction, beside the ``parent_org_id`` change. Its rows are the ones
        ``provision_default`` and ``_retire`` write, naming *actor_user_id*; it writes none itself.
        """
        if parent_org_id is None:
            await self.provision_default(session, company_id, actor_user_id=actor_user_id)
            return
        await self._retire(session, company_id, actor_user_id)

    async def stop_company_heartbeats(
        self, session: AsyncSession, company_id: uuid.UUID, actor_user_id: Optional[str] = None
    ) -> None:
        """Switch off every heartbeat of a company that is being soft-deleted (#15907).

        The dispatch gate refuses the runs of a deleted company (#24103); switching the
        heartbeats off also ends the attempts. Each agent switched off gets
        the same activity row as the single-agent toggle. The CEO then goes through the
        one retire path; no row is deleted and the setting stays switchable.
        """
        enabled = await session.execute(
            sa.select(AgentOrgNode.id, AgentOrgNode.heartbeat_cron).where(
                AgentOrgNode.company_id == company_id, AgentOrgNode.heartbeat_enabled.is_(True)
            )
        )
        for node_id, cron in enabled.all():
            await self._switch_off(session, company_id, node_id, cron, actor_user_id)
        await self._retire(session, company_id, actor_user_id)

    async def _switch_off(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        node_id: uuid.UUID,
        cron: Optional[str],
        actor: Optional[str],
    ) -> None:
        await session.execute(sa.update(AgentOrgNode).where(AgentOrgNode.id == node_id).values(heartbeat_enabled=False))
        await record_heartbeat_set(
            LLCActivityLogService(),
            session,
            str(company_id),
            node_id,
            actor,
            before={"heartbeat_enabled": True, "heartbeat_cron": cron},
            after={"heartbeat_enabled": False, "heartbeat_cron": cron},
            metadata={"reason": COMPANY_DELETED_REASON},
        )

    async def _retire(self, session: AsyncSession, company_id: uuid.UUID, actor_user_id: ActingUser) -> None:
        """Drop a sub-organization's CEO designation and make its default CEO node dormant.

        090's end state for a non-company: "no CEO, and a dormant node nothing
        schedules". Only the provisioned node (``ceo-<org id>``) is made dormant --
        an agent the owner hired and designated keeps running as an ordinary
        agent; it merely stops holding a position the organization no longer has.
        """
        await self.clear(session, company_id, actor_user_id=actor_user_id)
        node = await self._find_default_agent(session, default_ceo_slug(company_id), company_id)
        if node is None:
            return
        before = {"status": node.status, "heartbeat_enabled": node.heartbeat_enabled}
        node.heartbeat_enabled = False
        # Terminated is permanent ("no recovery path"); dormancy must not soften it.
        if node.status != LLCAgentStatus.TERMINATED.value:
            node.status = DORMANT_CEO_STATUS
            node.pause_reason = RETIRED_CEO_REASON
        await session.flush()
        after = {"status": node.status, "heartbeat_enabled": node.heartbeat_enabled}
        if after != before:
            event = ActivityEventType.COMPANY_CEO_RETIRED
            await self._audit(session, company_id, event, ("agent", node.id), actor_user_id, after)

    async def provision_default(
        self, session: AsyncSession, company_id: uuid.UUID, *, actor_user_id: ActingUser = None
    ) -> LLCCompanyCEO:
        """Give a company an agent CEO, creating the agent if it is absent.

        Returns the existing designation untouched when there already is one.
        Provisioning is not "make a new CEO" -- it is "ensure there is one" --
        and the difference matters at company creation, where a caller retrying
        must not displace a CEO an owner has since chosen.
        """
        existing = await self.designation(session, company_id)
        if existing is not None:
            return existing

        agent = await self._get_or_create_default_agent(session, company_id, actor_user_id=actor_user_id)
        return await self.set_ceo(
            session, company_id, RoleHolderType.AGENT.value, agent.id, actor_user_id=actor_user_id
        )

    async def _get_or_create_default_agent(
        self, session: AsyncSession, company_id: uuid.UUID, *, actor_user_id: ActingUser = None
    ) -> AgentOrgNode:
        """The company's default CEO agent, created on first use.

        Adoption is scoped to this company. ``agent_org_nodes.agent_id`` is
        unique **globally** (#15812), so a slug can in principle already be held
        by another company's agent -- and adopting it would install a foreign
        agent as this company's CEO. That case raises rather than adopting: a
        loud failure is recoverable, a cross-tenant CEO is not.

        The insert is wrapped in a savepoint so a concurrent caller that wins
        the race is adopted rather than crashing the outer transaction.
        """
        slug = default_ceo_slug(company_id)
        agent = await self._find_default_agent(session, slug, company_id)
        if agent is not None:
            # #15907: a node left dormant by a demotion (or by 090) is this
            # company's CEO again on promotion -- reused, never duplicated. Only a
            # demotion's own dormancy is lifted; any other stop stays for the owner
            # to resume. The heartbeat stays off: waking it is the owner's choice.
            if agent.status == DORMANT_CEO_STATUS and agent.pause_reason == RETIRED_CEO_REASON:
                agent.status = LLCAgentStatus.AVAILABLE.value
                agent.pause_reason = None
            return agent

        # Exempt from require_approval_for_hires (#8214) on purpose: a company needs its first agent, and no
        # board exists to approve it until it has one. Only the default CEO is created here, once per company.
        try:
            async with session.begin_nested():
                agent = AgentOrgNode(
                    agent_id=slug,
                    name=DEFAULT_CEO_NAME,
                    title=DEFAULT_CEO_TITLE,
                    org_role=DEFAULT_CEO_ORG_ROLE,
                    company_id=company_id,
                    # #15764: the person whose request made the company need it; none is the system's act.
                    created_by_user_id=requester_id(actor_user_id),
                )
                session.add(agent)
                await session.flush()
            index_after_commit(session, [slug], company_id)
            return agent
        except IntegrityError:
            # Someone else inserted it between the read and the write. Re-read
            # under the same company scope: if it is theirs, adopt it; if the
            # slug belongs to another company, `_find_default_agent` raises.
            adopted = await self._find_default_agent(session, slug, company_id)
            if adopted is None:
                raise
            return adopted

    async def _find_default_agent(
        self, session: AsyncSession, slug: str, company_id: uuid.UUID
    ) -> Optional[AgentOrgNode]:
        """The agent holding ``slug``, but only if it belongs to this company."""
        result = await session.execute(sa.select(AgentOrgNode).where(AgentOrgNode.agent_id == slug))
        agent = result.scalar_one_or_none()
        if agent is None:
            return None
        if not belongs_to_company(agent, company_id):
            raise ValueError(
                f"default CEO slug {slug!r} is already held by another company; "
                "refusing to adopt a foreign agent as CEO"
            )
        return agent
