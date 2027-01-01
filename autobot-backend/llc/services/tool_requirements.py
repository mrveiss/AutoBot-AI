# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which tools a workflow needs, and which a role lacks for it (#14844).

One producer: the process declares ``required_tools``. A workflow needs what the processes in
its graph need, including those of the meta skills it calls. Nothing is stored per workflow.

**"Not measured" is not "nothing missing".** A workflow that cannot be resolved, has no graph,
has no process step, or has a step whose process declares nothing is not fully measured. It is
reported ``missing`` when what *is* declared already names a tool the role does not carry, and
``not_measured`` otherwise, never ``ok``.

``llc_role_workflows.workflow_id`` is the string key of ``workflows`` (``company_id``,
``workflow_id``); graph nodes point at the row's UUID ``id``. A role is in charge of a workflow
through that attachment or as its Company OS ``owner_role_id``; both are checked.

Every query filters on ``company_id``. The company's graphs are loaded once and resolved in
memory, so a report costs the same number of queries whatever the number of roles.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.workflow import Workflow
from user_management.models.role import Role

from ..models.company_os import LLCProcess, LLCWorkflowNode
from ..models.company_os_enums import NodeKind, WorkflowKind
from ..models.role_tool import LLCRoleTool
from ..models.role_workflow import LLCRoleWorkflow
from .tool_registry_ref import tool_of


class ShortfallState(str, Enum):
    OK = "ok"
    MISSING = "missing"
    NOT_MEASURED = "not_measured"


@dataclass(frozen=True)
class RequiredTools:
    """The tools declared for a workflow, and whether that declaration is whole."""

    measured: bool
    tools: frozenset


@dataclass(frozen=True)
class RoleShortfall:
    """One (role, workflow) pair."""

    role_id: uuid.UUID
    role_name: str
    workflow_id: str
    state: ShortfallState
    missing: Tuple[str, ...]
    #: False when some step declares nothing, so ``missing`` may not be all of it.
    measured: bool


@dataclass(frozen=True)
class RequirementIndex:
    """One company's graphs, ready to answer per workflow without another query."""

    rows: Dict[str, uuid.UUID]  # workflow_id -> workflows.id
    nodes: Dict[uuid.UUID, list]  # workflows.id -> its graph nodes
    declared: Dict[uuid.UUID, Optional[list]]  # process id -> action keys, None = not declared

    def for_workflow(self, workflow_id: str) -> RequiredTools:
        """The union over the graph and every meta skill it reaches; cycles are visited once.

        The one walk: the shortfall, the detach warning and graph validation all ask it.
        """
        tools: Set[str] = set()
        measured, declarations = True, 0
        stack, seen = [self.rows.get(workflow_id)], set()
        while stack:
            row_id = stack.pop()
            if row_id in seen:
                continue
            seen.add(row_id)
            nodes = self.nodes.get(row_id, [])
            measured = measured and bool(nodes)
            for node in nodes:
                if node.kind == NodeKind.META_SKILL.value:
                    stack.append(node.meta_skill_row_id)
                elif node.kind == NodeKind.PROCESS.value:
                    keys = self.declared.get(node.process_id)
                    measured = measured and keys is not None
                    declarations += keys is not None
                    tools.update(tool_of(key) for key in keys or [])
        # A graph with no process step says nothing about tools.
        return RequiredTools(measured=measured and declarations > 0, tools=frozenset(tools))


async def load_requirements(session: AsyncSession, company_id: uuid.UUID) -> RequirementIndex:
    rows = await session.execute(select(Workflow.workflow_id, Workflow.id).where(Workflow.company_id == company_id))
    nodes: Dict[uuid.UUID, list] = defaultdict(list)
    found = await session.execute(select(LLCWorkflowNode).where(LLCWorkflowNode.company_id == company_id))
    for node in found.scalars():
        nodes[node.workflow_row_id].append(node)
    declared = await session.execute(
        select(LLCProcess.id, LLCProcess.required_tools).where(LLCProcess.company_id == company_id)
    )
    return RequirementIndex(
        rows={r.workflow_id: r.id for r in rows},
        nodes=dict(nodes),
        declared={r.id: r.required_tools for r in declared},
    )


async def required_tools_for_workflow(session: AsyncSession, company_id: uuid.UUID, workflow_id: str) -> RequiredTools:
    return (await load_requirements(session, company_id)).for_workflow(workflow_id)


async def role_workflows(session: AsyncSession, company_id: uuid.UUID) -> List[tuple]:
    """(role id, role name, workflow id) for every workflow a role is in charge of, once each."""
    attached = await session.execute(
        select(Role.id, Role.name, LLCRoleWorkflow.workflow_id)
        .join(LLCRoleWorkflow, LLCRoleWorkflow.role_id == Role.id)
        .where(Role.org_id == company_id, LLCRoleWorkflow.company_id == company_id)
    )
    owned = await session.execute(
        select(Role.id, Role.name, Workflow.workflow_id)
        .join(Workflow, Workflow.owner_role_id == Role.id)
        .where(
            Role.org_id == company_id,
            Workflow.company_id == company_id,
            Workflow.kind == WorkflowKind.WORKFLOW.value,
        )
    )
    pairs = {tuple(row) for row in attached.all()} | {tuple(row) for row in owned.all()}
    return sorted(pairs, key=lambda p: (p[1], p[2], str(p[0])))


async def _tools_by_role(session: AsyncSession, company_id: uuid.UUID) -> Dict[uuid.UUID, Set[str]]:
    rows = await session.execute(
        select(LLCRoleTool.role_id, LLCRoleTool.tool_name)
        .join(Role, Role.id == LLCRoleTool.role_id)
        .where(Role.org_id == company_id, LLCRoleTool.company_id == company_id)
    )
    held: Dict[uuid.UUID, Set[str]] = defaultdict(set)
    for role_id, tool_name in rows.all():
        held[role_id].add(tool_name)
    return held


def _shortfall(pair: tuple, required: RequiredTools, held: Set[str]) -> RoleShortfall:
    role_id, role_name, workflow_id = pair
    missing = tuple(sorted(required.tools - held))
    if missing:
        state = ShortfallState.MISSING
    else:
        state = ShortfallState.OK if required.measured else ShortfallState.NOT_MEASURED
    return RoleShortfall(role_id, role_name, workflow_id, state, missing, required.measured)


async def role_shortfall(session: AsyncSession, company_id: uuid.UUID) -> List[RoleShortfall]:
    """Every (role, workflow) of the company with its state, the ``ok`` ones included."""
    index = await load_requirements(session, company_id)
    held = await _tools_by_role(session, company_id)
    return [
        _shortfall(pair, index.for_workflow(pair[2]), held.get(pair[0], set()))
        for pair in await role_workflows(session, company_id)
    ]


async def detach_impact(session: AsyncSession, company_id: uuid.UUID, tool_name: str) -> Dict[str, List[tuple]]:
    """For the roles carrying *tool_name*: the (role, workflow) pairs that require it, and those
    whose requirements are not fully known, which therefore cannot be cleared."""
    index = await load_requirements(session, company_id)
    held = await _tools_by_role(session, company_id)
    impact: Dict[str, List[tuple]] = {"required_by": [], "not_measured": []}
    for role_id, _role_name, workflow_id in await role_workflows(session, company_id):
        if tool_name not in held.get(role_id, set()):
            continue
        required = index.for_workflow(workflow_id)
        if tool_name in required.tools:
            impact["required_by"].append((role_id, workflow_id))
        elif not required.measured:
            impact["not_measured"].append((role_id, workflow_id))
    return impact
