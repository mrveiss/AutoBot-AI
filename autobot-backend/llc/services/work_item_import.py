# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One implementation of "import a template's work items" (#20472).

``PortabilityService.execute_import`` (snapshots, template exports) and
``TemplateService.import_template`` (library and built-in templates) both call
:func:`import_work_items`, so every item goes through ``WorkItemService.create`` and
its hierarchy rules, parents are remapped from source ids to new ids, and an item that
cannot be created is reported with a reason code rather than dropped.
"""

import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.ids import time_ordered_id
from llc.models.enums import WorkItemStatus
from llc.models.membership import LLCCompanyMembership
from llc.models.sprint import LLCProject
from llc.services.company_os.errors import CompanyOsError
from llc.services.work_item_approval_categories import validated_approval_categories
from llc.services.work_item_hierarchy import HierarchyViolation
from llc.services.work_item_own_task import STATUS_TIMES
from security.named_company import parse_uuid

# Reason codes in ``skipped_work_items``; the UI maps each to a translated message.
REASON_NO_PROJECT = "no_project"
REASON_PROJECT_NOT_IMPORTED = "project_not_imported"
REASON_PARENT_MISSING = "parent_missing"
REASON_PARENT_NOT_IMPORTED = "parent_not_imported"
REASON_PARENT_CYCLE = "parent_cycle"
REASON_HIERARCHY = "hierarchy_violation"
# Field-level reasons: the item IS created, without the one value that cannot be restored (#21345);
# the exception is REASON_APPROVAL_CATEGORY_UNKNOWN below, which skips the whole item.
REASON_STATUS_INVALID = "status_invalid"
REASON_REVIEW_UNNAMED = "review_without_reviewer"
REASON_ASSIGNEE_AGENT_NOT_IMPORTED = "assignee_agent_not_imported"
REASON_ASSIGNEE_USER_NOT_MEMBER = "assignee_user_not_member"
REASON_ASSIGNEE_CONFLICT = "assignee_conflict"
REASON_TIMESTAMP_INVALID = "timestamp_invalid"
REASON_APPROVAL_CATEGORY_UNKNOWN = "approval_category_unknown"

KIND_SNAPSHOT = "snapshot"  # ``PortabilityService.export_snapshot``: the whole company
KIND_LIBRARY = "library"  # a library or built-in template: every item is part of it
FULL_IMPORT_KINDS = (KIND_SNAPSHOT, KIND_LIBRARY)

DEFAULT_PROJECT_NAME = "Imported Project"
DEFAULT_TYPE = "epic"
DEFAULT_PROJECT_STATUS = "backlog"  # the column default; "planning" is not a project status

_REASON_TEXT = {
    REASON_NO_PROJECT: "the template has no project for it",
    REASON_PROJECT_NOT_IMPORTED: "the project it names was not imported",
    REASON_PARENT_MISSING: "its parent is not in the import",
    REASON_PARENT_NOT_IMPORTED: "its parent could not be imported",
    REASON_PARENT_CYCLE: "its parent chain loops back on itself",
    REASON_HIERARCHY: "it breaks the work item hierarchy rules",
    REASON_STATUS_INVALID: "its status is not a work item status",
    REASON_REVIEW_UNNAMED: (
        "an import names no reviewer, so it was restored as in_progress; an assignee it shows may be that reviewer"
    ),
    REASON_ASSIGNEE_AGENT_NOT_IMPORTED: "its assignee agent was not imported",
    REASON_ASSIGNEE_USER_NOT_MEMBER: "its assignee is not a member of the target company",
    REASON_ASSIGNEE_CONFLICT: "it names both an agent and a user assignee, and only one is kept (the user)",
    REASON_TIMESTAMP_INVALID: "its lifecycle timestamp is not a date and time",
    REASON_APPROVAL_CATEGORY_UNKNOWN: "an approval category it requires is not a known category",
}

# Import-time lookups for the values a work item carries besides its own columns (#21345):
# ``agents`` maps a source agent node id -> the node id it got here; ``users`` is the set of source user ids
# that are members of the target company.
RestoreMap = Dict[str, Any]
_STATUS_VALUES = frozenset(s.value for s in WorkItemStatus)

# (item, company_id, project_id, parent_id) -> new work item id
ItemCreator = Callable[[Dict[str, Any], uuid.UUID, Optional[str], Optional[str]], Awaitable[Any]]
ProjectCreator = Callable[[Dict[str, Any], uuid.UUID], Awaitable[Any]]


def template_name(template: Dict[str, Any]) -> str:
    """The name a template goes by: its metadata name, else its company name."""
    meta = template.get("metadata") or {}
    return meta.get("name") or (template.get("company") or {}).get("name") or DEFAULT_PROJECT_NAME


def select_items(template: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The items to import: every item of a snapshot or library template, only the seeds of anything else.

    A payload with no ``export_kind`` (hand-built) or an unknown one is read as a template export, the
    narrower reading, so it never creates more than a template export would.
    """
    items = [*template.get("seed_work_items", []), *template.get("work_items", [])]
    if template.get("export_kind") in FULL_IMPORT_KINDS:
        return items
    return [i for i in items if i.get("is_seed")]


def _status_of(value: Any, _restore: RestoreMap) -> Tuple[Optional[str], Optional[str]]:
    """(status, reason): a restore records existing state, so a lifecycle status is kept, never a transition.

    Except review: the export names no reviewer, and nothing enters review without one (#21645).
    """
    if str(value) == WorkItemStatus.IN_REVIEW.value:
        return WorkItemStatus.IN_PROGRESS.value, REASON_REVIEW_UNNAMED
    return (value, None) if str(value) in _STATUS_VALUES else (None, REASON_STATUS_INVALID)


def _agent_of(value: Any, restore: RestoreMap) -> Tuple[Optional[str], Optional[str]]:
    new = restore["agents"].get(str(value))
    return (new, None) if new else (None, REASON_ASSIGNEE_AGENT_NOT_IMPORTED)


def _user_of(value: Any, restore: RestoreMap) -> Tuple[Optional[str], Optional[str]]:
    user = parse_uuid(value)
    return (str(user), None) if user and str(user) in restore["users"] else (None, REASON_ASSIGNEE_USER_NOT_MEMBER)


def _moment_of(value: Any, _restore: RestoreMap) -> Tuple[Optional[datetime], Optional[str]]:
    """(aware datetime, reason): an exported ISO timestamp; one without an offset is read as UTC."""
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None, REASON_TIMESTAMP_INVALID
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)), None


def _approval_of(value: Any, _restore: RestoreMap) -> Tuple[Optional[List[str]], Optional[str]]:
    """(categories, reason): fail closed, so one unknown category (or a non-string one) rejects them all.

    Keeping only the valid ones would create the item with a weaker gate than its author wrote, or none, so
    the caller skips the whole item (and its children) on this reason instead of creating it without the field.
    """
    asked = value if isinstance(value, list) else [value]
    if not all(isinstance(category, str) for category in asked):
        return None, REASON_APPROVAL_CATEGORY_UNKNOWN
    try:
        return validated_approval_categories(asked), None
    except CompanyOsError:
        return None, REASON_APPROVAL_CATEGORY_UNKNOWN


_RESTORED_FIELDS = (
    ("status", _status_of),
    *((name, _moment_of) for name in STATUS_TIMES),
    ("assignee_agent_id", _agent_of),
    ("assignee_user_id", _user_of),
    ("requires_approval_before", _approval_of),
)


def restorable(item: Dict[str, Any], restore: RestoreMap) -> Tuple[Dict[str, Any], List[Tuple[str, str]]]:
    """(item holding only restorable values, [(field, reason)] for each one that is not); ids are remapped.

    The caller skips the whole item when a reason is ``REASON_APPROVAL_CATEGORY_UNKNOWN``.
    """
    clean, dropped = dict(item), []
    for field, resolve in _RESTORED_FIELDS:
        if not item.get(field):
            clean.pop(field, None)
            continue
        value, reason = resolve(item[field], restore)
        if value is None:
            clean.pop(field)
        else:
            clean[field] = value
        if reason:
            dropped.append((field, reason))
    if clean.get("assignee_agent_id") and clean.get("assignee_user_id"):
        # One assignee only, as ``WorkItemService.update`` enforces: the user is kept, the agent is reported.
        clean.pop("assignee_agent_id")
        dropped.append(("assignee_agent_id", REASON_ASSIGNEE_CONFLICT))
    return clean, dropped


def _skip_field(report: Dict[str, Any], item: Dict[str, Any], field: str, reason: str) -> None:
    """A value that could not be restored: reported with its reason code; the item itself was created."""
    title = item.get("title", "")
    source_id = str(item["id"]) if item.get("id") else None
    report["skipped_items"].append({"title": title, "source_id": source_id, "reason": reason, "field": field})
    report["warnings"].append(f"Work item {title!r} imported without its {field}: {_REASON_TEXT[reason]}")


def _skip(report: Dict[str, Any], item: Dict[str, Any], reason: str, detail: str = "") -> None:
    title = item.get("title", "")
    entry = {"title": title, "source_id": str(item["id"]) if item.get("id") else None, "reason": reason}
    report["skipped_items"].append(entry)
    report["skipped_titles"].append(title)
    report["warnings"].append(f"Work item {title!r} skipped: {_REASON_TEXT[reason]}{detail}")


def _project_for(item: Dict[str, Any], project_ids: Dict[str, str], parent_project: Optional[str] = None) -> tuple:
    """(project id, reason): the project it names, else its landed parent's, else the first one."""
    named = item.get("project_id")
    if named:
        found = project_ids.get(str(named))
        return found, (None if found else REASON_PROJECT_NOT_IMPORTED)
    fallback = parent_project or next(iter(project_ids.values()), None)
    return fallback, (None if fallback else REASON_NO_PROJECT)


def _parent_state(item: Dict[str, Any], source_ids: set, landed: Dict[str, str], failed: set) -> str:
    """'root', 'ready', 'wait', or the reason the item can never be created."""
    parent = item.get("parent_id")
    if not parent:
        return "root"
    parent = str(parent)
    if parent in landed:
        return "ready"
    if parent not in source_ids:
        return REASON_PARENT_MISSING
    return REASON_PARENT_NOT_IMPORTED if parent in failed else "wait"


async def _create_one(item, parent_new, ctx) -> bool:
    landed, report = ctx["landed"], ctx["report"]
    parent_project = ctx["landed_projects"].get(parent_new) if parent_new else None
    project_id, reason = _project_for(item, ctx["project_ids"], parent_project)
    if reason:
        _skip(report, item, reason)
        return False
    clean, dropped = restorable(item, ctx["restore"])
    if any(reason == REASON_APPROVAL_CATEGORY_UNKNOWN for _, reason in dropped):
        _skip(report, item, REASON_APPROVAL_CATEGORY_UNKNOWN)  # fail closed: never create it with a weaker gate
        return False
    try:
        new_id = await ctx["create"](clean, ctx["company_id"], project_id, parent_new)
    except HierarchyViolation as exc:
        _skip(report, item, REASON_HIERARCHY, f" ({exc})")
        return False
    report["created"].append(str(new_id))
    ctx["landed_projects"][str(new_id)] = project_id
    for field, field_reason in dropped:
        _skip_field(report, item, field, field_reason)
    if item.get("id"):
        landed[str(item["id"])] = str(new_id)
    return True


async def _create_pass(pending, source_ids, ctx) -> List[Dict[str, Any]]:
    """One topological sweep: create every item whose parent has landed; return those still waiting."""
    landed, failed, report = ctx["landed"], ctx["failed"], ctx["report"]
    waiting = []
    for item in pending:
        state = _parent_state(item, source_ids, landed, failed)
        if state == "wait":
            waiting.append(item)
        elif state in ("root", "ready"):
            parent_new = landed[str(item["parent_id"])] if state == "ready" else None
            ok = await _create_one(item, parent_new, ctx)
            if not ok and item.get("id"):
                failed.add(str(item["id"]))
        else:
            _skip(report, item, state)
            if item.get("id"):
                failed.add(str(item["id"]))
    return waiting


def _import_context(company_id, project_ids, create_item, restore: Optional[RestoreMap]) -> Dict[str, Any]:
    """The mutable state one :func:`import_work_items` run threads through its passes."""
    return {
        "landed": {},
        "landed_projects": {},  # new work item id -> the project it was created in
        "failed": set(),
        "report": {"created": [], "skipped_items": [], "skipped_titles": [], "warnings": []},
        "company_id": company_id,
        "project_ids": project_ids,
        "create": create_item,
        "restore": restore or {"agents": {}, "users": set()},
    }


async def import_work_items(
    items: List[Dict[str, Any]],
    company_id: uuid.UUID,
    project_ids: Dict[str, str],
    create_item: ItemCreator,
    restore: Optional[RestoreMap] = None,
) -> Dict[str, Any]:
    """Create ``items`` parents-first so each parent exists when its child is validated.

    ``restore`` (see :func:`build_restore_map`) decides which exported status and assignees can be kept; with
    none, an item keeps its status when it is a valid one and loses any assignee. A value that cannot be
    restored is reported as a skip with a ``field`` and the item is still created, except an unknown or
    non-string ``requires_approval_before`` category: that skips the whole item and its children.

    Returns ``{"created": [ids], "skipped_items": [{title, source_id, reason}], "skipped_titles", "warnings"}``.
    """
    source_ids = {str(i["id"]) for i in items if i.get("id")}
    ctx = _import_context(company_id, project_ids, create_item, restore)
    report = ctx["report"]
    pending = list(items)
    while pending:
        remaining = await _create_pass(pending, source_ids, ctx)
        if len(remaining) == len(pending):
            for item in remaining:
                _skip(report, item, REASON_PARENT_CYCLE)
            break
        pending = remaining
    return report


def merge_report(
    report: Dict[str, Any], created: Dict[str, Any], skipped: Dict[str, Any], warnings: List[str]
) -> List[Dict[str, Any]]:
    """Fold an :func:`import_work_items` report into the import result; return the structured skips."""
    created["work_items"].extend(report["created"])
    skipped["work_items"].extend(report["skipped_titles"])
    warnings.extend(report["warnings"])
    return report["skipped_items"]


async def create_project(session: AsyncSession, project: Dict[str, Any], company_id: uuid.UUID) -> uuid.UUID:
    """Insert one project for the import."""
    new_id = time_ordered_id()
    session.add(
        LLCProject(
            id=new_id,
            company_id=company_id,
            name=project.get("name", DEFAULT_PROJECT_NAME),
            description=project.get("description"),
            status=project.get("status", DEFAULT_PROJECT_STATUS),
        )
    )
    await session.flush()
    return new_id


def _work_item_kwargs(
    item: Dict[str, Any],
    project_id: Optional[str],
    parent_id: Optional[str],
    actor_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """The ``WorkItemService.create`` keyword arguments for one exported item, all but the company.

    The caller names the company at the call itself (#15989), where a reader and the scan of those calls see it.
    """
    from llc.models.enums import WorkItemPriority, WorkItemType  # noqa: PLC0415

    return {
        "type": WorkItemType(item.get("type") or DEFAULT_TYPE),
        "title": item.get("title", ""),
        "description": item.get("description"),
        "priority": WorkItemPriority(item.get("priority", "medium")),
        "status": WorkItemStatus(item["status"]) if item.get("status") else None,
        "status_times": {n: item[n] for n in STATUS_TIMES if item.get(n)},
        "assignee_agent_id": item.get("assignee_agent_id"),
        "assignee_user_id": item.get("assignee_user_id"),
        "labels": item.get("labels", []),
        "requires_approval_before": item.get("requires_approval_before"),
        "project_id": project_id,
        "parent_id": parent_id,
        "wake_agents": False,
        "actor_user_id": actor_user_id,
    }


async def create_work_item(
    session: AsyncSession,
    item: Dict[str, Any],
    company_id: uuid.UUID,
    project_id: Optional[str],
    parent_id: Optional[str] = None,
    *,
    actor_user_id: Optional[str] = None,
) -> uuid.UUID:
    """Create a work item through ``WorkItemService``, so the hierarchy rules apply.

    No agent is woken: an import records existing work, it does not hand anyone a new assignment.
    The row's ``work_item.created`` activity names *actor_user_id*, the user who ran the import.
    """
    from llc.services.accessors import get_work_item_service  # noqa: PLC0415

    service = get_work_item_service()
    fields = _work_item_kwargs(item, project_id, parent_id, actor_user_id)
    created = await service.create(session, company_id=str(company_id), **fields)
    return created.id


async def import_projects(
    session: AsyncSession, template: Dict[str, Any], company_id: uuid.UUID, created: Dict[str, Any]
) -> Dict[str, str]:
    """Import the template's projects; map source id -> new id.

    A template with work items but no projects gets one project named after it, so every item has a home. An
    item that names a source project the template does not carry goes to that project too: ``_project_for``
    resolves a named id only through this map, so without the alias the item would be skipped
    ``project_not_imported`` and the project made for it would stay empty (#21345).
    """
    projects = list(template.get("projects", []))
    fallback = not projects and bool(select_items(template))
    if fallback:
        projects = [{"id": None, "name": template_name(template)}]
    project_ids: Dict[str, str] = {}
    for project in projects:
        new_id = await create_project(session, project, company_id)
        created["projects"].append(str(new_id))
        project_ids[str(project.get("id"))] = str(new_id)
    if fallback:
        for named in {str(i["project_id"]) for i in select_items(template) if i.get("project_id")}:
            project_ids[named] = project_ids["None"]
    return project_ids


async def _new_node_ids(session: AsyncSession, company_id: uuid.UUID, slugs: List[str]) -> Dict[str, str]:
    """slug -> the id of the agent node this company holds under it."""
    if not slugs:
        return {}
    from models.agent_org import AgentOrgNode  # noqa: PLC0415

    rows = await session.execute(
        sa.select(AgentOrgNode.agent_id, AgentOrgNode.id).where(
            AgentOrgNode.company_id == company_id, AgentOrgNode.agent_id.in_(slugs)
        )
    )
    return {str(slug): str(node_id) for slug, node_id in rows}


async def _member_users(session: AsyncSession, company_id: uuid.UUID, items: List[Dict[str, Any]]) -> Set[str]:
    """The source user ids on ``items`` that are members of the target company."""
    named = set()
    for item in items:
        user = parse_uuid(item.get("assignee_user_id"))
        if user:  # anything else is not a user id: _user_of reports it as not a member
            named.add(user)
    if not named:
        return set()
    rows = await session.execute(
        sa.select(LLCCompanyMembership.user_id).where(
            LLCCompanyMembership.company_id == company_id, LLCCompanyMembership.user_id.in_(named)
        )
    )
    return {str(user_id) for (user_id,) in rows}


async def build_restore_map(
    session: AsyncSession,
    template: Dict[str, Any],
    company_id: uuid.UUID,
    landed_agents: Optional[Dict[str, str]] = None,
) -> RestoreMap:
    """What an item's exported assignees map to here.

    ``landed_agents`` is source agent slug -> the slug it landed under (agents skipped on import are absent). An
    item's ``assignee_agent_id`` is the exporting node's id, which the export carries as the agent's ``node_id``.
    """
    landed_agents = landed_agents or {}
    by_node = {str(a["node_id"]): a["agent_id"] for a in template.get("agents", []) if a.get("node_id")}
    new_ids = await _new_node_ids(session, company_id, sorted(set(landed_agents.values())))
    agents = {
        node: new_ids[landed_agents[slug]] for node, slug in by_node.items() if landed_agents.get(slug) in new_ids
    }
    return {"agents": agents, "users": await _member_users(session, company_id, select_items(template))}


async def import_template_work(
    session: AsyncSession,
    template: Dict[str, Any],
    company_id: uuid.UUID,
    created: Dict[str, Any],
    skipped: Dict[str, Any],
    warnings: List[str],
    create_item: Optional[ItemCreator] = None,
    landed_agents: Optional[Dict[str, str]] = None,
    *,
    actor_user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """The public seam both imports call: projects, then work items parents-first.

    *actor_user_id* is the user who ran the import; the default creator names it on each item's row.

    Returns the structured skip list (title, source_id, reason code); ``created``, ``skipped`` and
    ``warnings`` are filled in place.
    """
    project_ids = await import_projects(session, template, company_id, created)

    async def _default(item, cid, project_id, parent_id):  # noqa: ANN001, ANN202
        return await create_work_item(session, item, cid, project_id, parent_id, actor_user_id=actor_user_id)

    restore = await build_restore_map(session, template, company_id, landed_agents)
    report = await import_work_items(select_items(template), company_id, project_ids, create_item or _default, restore)
    return merge_report(report, created, skipped, warnings)
