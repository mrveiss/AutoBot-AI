# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""LLC module enum SSOT (GH#8261).

All LLC enums are defined here and imported everywhere — never redefined in
service or API files. This prevents the 23+ *Status enum duplication pattern
found in GH#7265 and GH#7504.

LLCAgentStatus decision: define a separate LLC-scoped enum (not extending the
canonical AgentStatus) because LLC agents have lifecycle states specific to
sprint/work-item assignment that don't map cleanly to the system-level
AgentStatus values. Cross-reference: GH#7504.
"""

from enum import Enum

from autobot_shared.status_enums import Priority
from models.approval import ApprovalStatus, ApprovalType  # noqa: F401


def pg_enum_values(enum_cls: type[Enum]) -> list[str]:
    """``values_callable`` for ``sa.Enum`` so a create_all-built Postgres enum
    uses each member's ``.value`` (lowercase) — not its NAME (#9980).

    Every enum here is ``UPPERCASE = "lowercase"``. Generic ``sa.Enum(EnumCls)``
    defaults to member NAMES as the Postgres enum labels, so a create_all
    bootstrap built ``approvalstatus`` as ``{PENDING, …}`` while the Alembic
    migrations build it as ``{pending, …}``. The ORM then binds members by
    name and ``server_default=ApprovalStatus.PENDING.value`` ('pending') is
    invalid against the create_all-built type. Passing this callable makes the
    model-built type and the ORM bind values match the migration-built ones.
    """
    return [member.value for member in enum_cls]


class WorkItemType(str, Enum):
    """Type of LLC work item (GH#8213).

    Hierarchy: epic → feature → pbi → task/bug/subtask/spike/risk.
    """

    EPIC = "epic"
    FEATURE = "feature"
    PBI = "pbi"
    TASK = "task"
    BUG = "bug"
    SUBTASK = "subtask"
    SPIKE = "spike"
    RISK = "risk"


class WorkItemStatus(str, Enum):
    """Status of an LLC work item (GH#8213)."""

    BACKLOG = "backlog"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    IN_REVIEW = "in_review"
    DONE = "done"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


#: The four rungs a work item is ranked on, in declaration order. Members are DERIVED from the
#: canonical `Priority` (#18098), not re-typed: the vocabulary has one home. Deliberately a
#: subset -- the database enum `workitempriority` has exactly these four labels and the API
#: accepts exactly these four, so `normal` and `urgent` must not become valid here.
_WORK_ITEM_PRIORITIES = (Priority.CRITICAL, Priority.HIGH, Priority.MEDIUM, Priority.LOW)

WorkItemPriority = Enum(
    "WorkItemPriority",
    [(p.name, p.value) for p in _WORK_ITEM_PRIORITIES],
    type=str,
    module=__name__,
)
WorkItemPriority.__doc__ = "Priority of an LLC work item (GH#8213)."


class BudgetMode(str, Enum):
    """Budget tracking mode for LLC agents (GH#8997).

    DOLLARS: track spend in USD (default, priced via llm_shared.pricing.sync_cache, #16230)
    TOKENS: track spend in token counts (for subscription/free-tier users)
    """

    DOLLARS = "dollars"
    TOKENS = "tokens"


class LLCCompanyStatus(str, Enum):
    """Lifecycle status of a company within the LLC module (GH#8211)."""

    ONBOARDING = "onboarding"
    ACTIVE = "active"
    PAUSED = "paused"
    OFFBOARDING = "offboarding"
    ARCHIVED = "archived"


class LLCAgentStatus(str, Enum):
    """LLC-scoped agent lifecycle status (GH#8225).

    Separate from canonical AgentStatus — LLC agents have sprint/work-item
    assignment states that don't exist at the system level. See module docstring
    for the rationale.
    """

    AVAILABLE = "available"
    ASSIGNED = "assigned"
    IN_SPRINT = "in_sprint"
    ON_LEAVE = "on_leave"
    ONBOARDING = "onboarding"
    OFFBOARDING = "offboarding"
    INACTIVE = "inactive"
    PAUSED = "paused"
    TERMINATED = "terminated"


#: An agent in one of these never starts a run; ``scheduler/dispatch_gate.py`` is the gate (#19240).
UNDISPATCHABLE_AGENT_STATUSES = frozenset(
    {LLCAgentStatus.PAUSED.value, LLCAgentStatus.INACTIVE.value, LLCAgentStatus.TERMINATED.value}
)


class SprintStatus(str, Enum):
    """Status of a sprint (GH#8219)."""

    PLANNING = "planning"
    ACTIVE = "active"
    REVIEW = "review"
    RETROSPECTIVE = "retrospective"
    SPRINT_CLOSED = "closed"
    CANCELLED = "cancelled"


class PlanGroupStatus(str, Enum):
    """Status of a portfolio or a program: the ``portfoliostatus`` and ``programstatus`` types (#17694)."""

    ACTIVE = "active"
    PAUSED = "paused"
    ARCHIVED = "archived"


class ProjectWorkStatus(str, Enum):
    """Work status of a project: the ``projectstatus`` type (#17694). Its archive lifecycle is a separate column."""

    BACKLOG = "backlog"
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class FindingProposalStatus(str, Enum):
    """Status of an analytics finding proposal (#11271)."""

    PENDING = "pending"
    PROMOTED = "promoted"
    DISMISSED = "dismissed"


# ApprovalType and ApprovalStatus (GH#8214) moved to models.approval (#17043)
# -- imported at the top of this module and re-exported so every existing
# ``from .enums import ApprovalType`` / ``from ..models.enums import
# ApprovalStatus`` keeps working unchanged.


class LLCRunStatus(str, Enum):
    """Unified run status for heartbeat and adapter runs (GH#8261).

    Consolidates both heartbeat-specific states (QUEUED) and adapter-common states.
    Rows written before one vocabulary was settled keep their old value; calling the
    enum with one of those reads as the member it means (``_missing_``, #14772).
    """

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    RATE_LIMITED = "rate_limited"
    # GH#9951: heartbeat was not dispatched to any adapter (no adapter / CLI
    # absent / no agent_class) — degraded, distinct from COMPLETED or FAILED.
    SKIPPED = "skipped"
    # GH#10218: subscription quota exhausted — no retry; the agent is auto-paused
    # and the board is notified. Distinct from RATE_LIMITED (which backs off and
    # retries the same run when a per-minute API rate limit is hit).
    QUOTA_EXHAUSTED = "quota_exhausted"
    # #16817: the stalled-run sweep decided this run was over because nothing
    # reported on it, NOT because an adapter timed out. Four sites set TIMEOUT
    # (http_adapter, subprocess_base, heartbeat_scheduler, and the sweep), so
    # TIMEOUT alone cannot say which happened and a consumer had to match the
    # `error` text to find out. Terminal by construction: `is_terminal` is a
    # deny-list over {QUEUED, RUNNING}, so a new member needs no edit there.
    STALLED = "stalled"

    def is_terminal(self) -> bool:
        """True once the run has reached a final state (not queued/running).

        Single source of truth for the terminal/non-terminal split (GH#9777),
        replacing ad-hoc ``status in (COMPLETED, FAILED)`` / ``{QUEUED, RUNNING}``
        checks scattered across the scheduler and adapters.
        """
        return self not in _NONTERMINAL_RUN_STATUSES

    @classmethod
    def _missing_(cls, value: object) -> "LLCRunStatus | None":
        """The member an older stored value stands for; None (a ValueError) for anything else."""
        return _FORMER_RUN_STATUS_VALUES.get(value) if isinstance(value, str) else None


# Run states that are still in flight; everything else is terminal (GH#9777).
_NONTERMINAL_RUN_STATUSES = frozenset({LLCRunStatus.QUEUED, LLCRunStatus.RUNNING})

#: Values older rows still hold: the liveness monitor wrote ``timed_out``, the heartbeat scheduler ``succeeded``.
#: They are read, never written, and no row is rewritten (#14772).
_FORMER_RUN_STATUS_VALUES = {"timed_out": LLCRunStatus.TIMEOUT, "succeeded": LLCRunStatus.COMPLETED}


def stored_run_statuses(status: str) -> list[str]:
    """Every value a run row can hold for *status*, so a filter also finds the older rows (#14772)."""
    try:
        member = LLCRunStatus(status)
    except ValueError:
        return [status]
    return [member.value, *(old for old, now in _FORMER_RUN_STATUS_VALUES.items() if now is member)]


class HeartbeatInvocationSource(str, Enum):
    """How a heartbeat run was triggered (GH#8225, GH#9624, #19582).

    The four ``WORK_ITEM_*`` / ``AGENT_MENTIONED`` / ``APPROVAL_DECIDED`` members are
    the event wakes: they start a run through ``llc.scheduler.event_wake.wake_agent``
    whether or not the agent's periodic heartbeat is on.
    """

    SCHEDULER = "scheduler"
    MANUAL = "manual"
    CALLBACK = "callback"
    WORK_ITEM_COMMENTED = "work_item_commented"
    WORK_ITEM_ASSIGNED = "work_item_assigned"
    AGENT_MENTIONED = "agent_mentioned"
    APPROVAL_DECIDED = "approval_decided"


class ContextMode(str, Enum):
    """Context window loading mode for heartbeat runs."""

    THIN = "thin"
    FAT = "fat"


class CoWorkerType(str, Enum):
    """DEPRECATED — use :class:`AssigneeType` (GH#8230, converged in #13970).

    This and ``AssigneeType`` described the same axis — is this actor an agent or
    a person — with different strings for the person side (``"human"`` here,
    ``"user"`` there). That fork produced a live bug: #13954, a Kanban swimlane
    filtering ``assignee_type == "human"`` against a backend that only ever wrote
    ``"user"``, which matched nothing for months.

    ``AssigneeType`` won because a *contact* (#13969) is also a human, so
    ``"human"`` stops discriminating the moment the third person kind exists,
    while ``"user"`` keeps naming exactly one thing: a ``users`` row.

    Retained only so a stored ``"human"`` can still be recognised during the
    transition — see ``migrations/versions/20260815_075_co_worker_type_human_to_user.py``.
    Do not use in new code, and never compare across the two: both are
    ``str``-mixin enums, so ``AssigneeType.AGENT == CoWorkerType.AGENT`` is
    silently ``True`` while ``AssigneeType.USER == CoWorkerType.HUMAN`` is
    silently ``False``.
    """

    AGENT = "agent"
    HUMAN = "human"


class AssigneeType(str, Enum):
    """Discriminator for the primary assignee of a work item (GH#13937).

    Selects between ``assignee_agent_id`` and ``assignee_user_id`` on
    ``LLCWorkItem``. Values match the string literals already persisted by
    existing rows ("user" / "agent") — additive only, no data migration.
    The column itself stays ``String(16)`` (same *column* pattern as
    ``co_worker_type`` / ``CoWorkerType`` above); every write site must
    construct/compare through this enum instead of a bare string literal so
    an invalid value raises at write time rather than being silently stored.

    Converged in #13970: ``co_worker_type`` now uses this enum too, so there is
    one vocabulary for the actor axis. Historically the column-pattern
    precedent above was NOT a vocabulary precedent — this
    enum's human-actor member is ``USER = "user"``, while ``CoWorkerType``'s
    is ``HUMAN = "human"`` — same axis (agent vs. human), different string
    for the human side. Applying one enum's member to the other field is
    exactly the bug in #13954 (a frontend filter compared ``assignee_type``
    against ``'human'``, which this enum never emits). Converged in #13970. Because both are ``str``-mixin enums,
    ``AssigneeType.AGENT == CoWorkerType.AGENT`` is silently ``True`` while
    ``AssigneeType.USER == CoWorkerType.HUMAN`` is silently ``False`` —
    never compare across the two enums.
    """

    USER = "user"
    AGENT = "agent"


class RoleHolderType(str, Enum):
    """Who currently holds a role (#14221 step 2).

    A **different axis** from :class:`AssigneeType`, not a wider version of it.
    ``AssigneeType`` answers "who is working this work item"; this answers "who
    occupies this role". They overlap on two members and diverge on the third,
    which is exactly the shape that has bitten this module before — so:

    **Never compare a member of this enum with a member of another.** Both are
    ``str``-mixin enums, so ``RoleHolderType.AGENT == AssigneeType.AGENT`` is
    silently ``True`` while a ``CONTACT`` holder compares equal to nothing at
    all. That silent-True/silent-False pair is #13954's defect exactly.

    ``CONTACT`` is why this is a separate enum rather than a new member on
    ``AssigneeType``. Owner framing:

        user = human, but not all humans are users — they could be part of a
        process, like a contact person you send email to or call

    A contact can therefore *hold a role* ("external accountant", "supplier
    escalation contact") without ever being a user. Adding ``CONTACT`` to
    ``AssigneeType`` instead would silently widen what a **work item** may be
    assigned to, since assignment validates by enum membership — a data-model
    change smuggled in as a vocabulary edit.

    Minting a new vocabulary is deliberate and was checked first: no enum in
    this codebase declares a ``contact`` member at all, so there was nothing to
    reuse. Registered in #14263's inventory rather than left to become another
    unowned status vocabulary.
    """

    USER = "user"
    AGENT = "agent"
    CONTACT = "contact"


class AssignmentType(str, Enum):
    """How a work item was assigned to an agent (GH#8230)."""

    MANUAL = "manual"
    AUTO = "auto"
    DELEGATED = "delegated"
    INHERITED = "inherited"


class BoardType(str, Enum):
    """Type of LLC board (GH#8221)."""

    KANBAN = "kanban"
    SPRINT = "sprint"


class MembershipRole(str, Enum):
    """Role of a human user within an LLC company (GH#8223).

    NOT the platform RBAC vocabulary. Three unrelated enums use the word "role"
    and share string values with nothing at the type level keeping them apart
    (#14024) — this one answers "what is this person within this company?",
    ``autobot_shared.auth.permissions.Role`` answers "what may this account do
    on the platform?", and ``CategoryDefaults.ROLE_*`` answers "who wrote this
    chat message?".

    ``"admin"`` is in this vocabulary AND in ``auth.permissions.Role``, so a
    company admin and a platform admin are the same string and different
    authority. Never pass one where the other is expected; the overlap is
    asserted in ``security/roles_do_not_collide_test.py``.

    Member order matches the deployed (migration-built) enum label order so a
    create_all-built ``membershiprole`` sorts identically to a migration-built
    one (GH#10076): migration 031 created ('owner','admin','member','guest') and
    043 appended 'lead' at the end via ALTER TYPE ADD VALUE.
    """

    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    GUEST = "guest"
    LEAD = "lead"


class RoutineStatus(str, Enum):
    """Lifecycle status of an LLC routine (GH#8229)."""

    ACTIVE = "active"
    PAUSED = "paused"
    ARCHIVED = "archived"


class RoutineProduces(str, Enum):
    """What a routine creates on each fire (GH#8229)."""

    NEW_WORK_ITEM = "new_work_item"
    UPDATES_RECURRING = "updates_recurring"


class ExternalPMType(str, Enum):
    """External project management system type (GH#8257)."""

    JIRA = "jira"
    AZURE_DEVOPS = "azure_devops"
    TRELLO = "trello"
    ASANA = "asana"
    NONE = "none"


class LLCSyncEvent(str, Enum):
    """LLC work item events published to Redis pub/sub (GH#8257)."""

    CREATED = "created"
    TRANSITIONED = "transitioned"
    COMMENTED = "commented"
    COMPLETED = "completed"


class WorkProductType(str, Enum):
    """Type of work product artifact produced by an agent (GH#8242)."""

    CODE = "code"
    DOCUMENT = "document"
    REPORT = "report"
    PLAN_DOCUMENT = "plan"
    SCREENSHOT = "screenshot"
    PR_LINK = "pr_link"
    OTHER = "other"


class WorkItemRelationType(str, Enum):
    """Relation type between two LLC work items (GH#8252).
    ``blocks`` and ``blocked_by`` are mirrors: adding A→B blocks creates B→A blocked_by.
    """

    BLOCKS = "blocks"
    BLOCKED_BY = "blocked_by"
    DUPLICATES = "duplicates"
    RELATES_TO = "relates_to"


class ActivityEventType(str, Enum):
    """Typed enum for all LLC activity log event_type strings.

    Using an enum prevents bare string literals scattered across 13+ issues
    and catches misspellings at import time rather than at query time.
    """

    # Company lifecycle
    COMPANY_CREATED = "company.created"
    COMPANY_UPDATED = "company.updated"
    COMPANY_STATUS_CHANGED = "company.status_changed"
    COMPANY_ARCHIVED = "company.archived"
    COMPANY_EXPORT_TEMPLATE = "company.export_template"
    COMPANY_EXPORT_SNAPSHOT = "company.export_snapshot"

    # Agent lifecycle
    AGENT_HIRED = "agent.hired"
    PROJECT_MANAGER_SET = "project.manager_set"
    PROJECT_LEAD_SET = "project.lead_set"
    PROJECT_MEMBER_ADDED = "project.member_added"
    PROJECT_GRANT_ISSUED = "project.grant_issued"
    PROJECT_GRANT_REVOKED = "project.grant_revoked"
    PROJECT_MEMBER_REMOVED = "project.member_removed"
    AGENT_ASSIGNED = "agent.assigned"
    AGENT_UNASSIGNED = "agent.unassigned"
    AGENT_STATUS_CHANGED = "agent.status_changed"
    AGENT_OFFBOARDED = "agent.offboarded"
    AGENT_CAPABILITY_INDEX_FAILED = "agent.capability_index_failed"  # #14864: the save stands, the search misses it

    # Human membership (#19987): a membership audit filters on these, not on entity_type.
    # Rows logged before #19987 keep agent.assigned/agent.unassigned: history queries must include both families.
    MEMBERSHIP_ADDED = "membership.added"
    MEMBERSHIP_ROLE_CHANGED = "membership.role_changed"
    MEMBERSHIP_REMOVED = "membership.removed"

    # Work item lifecycle
    WORK_ITEM_CREATED = "work_item.created"
    WORK_ITEM_UPDATED = "work_item.updated"
    WORK_ITEM_STATUS_CHANGED = "work_item.status_changed"
    WORK_ITEM_ASSIGNED = "work_item.assigned"
    WORK_ITEM_COMPLETED = "work_item.completed"
    WORK_ITEM_CANCELLED = "work_item.cancelled"
    WORK_ITEM_HANDOFF = "work_item.handoff"
    WORK_ITEM_REVIEW_APPROVED = "work_item.review_approved"
    WORK_ITEM_REVIEW_CHANGES_REQUESTED = "work_item.review_changes_requested"
    WORK_ITEM_COWORKER_SET = "work_item.coworker_set"
    WORK_ITEM_COWORKER_CLEARED = "work_item.coworker_cleared"
    WORK_ITEM_RELATION_ADDED = "work_item.relation_added"
    WORK_ITEM_RELATION_REMOVED = "work_item.relation_removed"

    # Sprint lifecycle
    SPRINT_CREATED = "sprint.created"
    SPRINT_STARTED = "sprint.started"
    SPRINT_COMPLETED = "sprint.completed"
    SPRINT_CANCELLED = "sprint.cancelled"
    SPRINT_ITEM_ADDED = "sprint.item_added"
    SPRINT_ITEM_REMOVED = "sprint.item_removed"

    # Approval lifecycle
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_APPROVED = "approval.approved"
    APPROVAL_REJECTED = "approval.rejected"
    APPROVAL_WITHDRAWN = "approval.withdrawn"

    # Board instant controls (GH#8256 — FR-GOV-05)
    CONTROL_AGENT_PAUSED = "control.agent_paused"
    # #21056: a pause request for an agent that is already paused; changes no state, so it is not a second "paused".
    CONTROL_AGENT_PAUSE_REPEATED = "control.agent_pause_repeated"
    CONTROL_AGENT_RESUMED = "control.agent_resumed"
    CONTROL_AGENT_TERMINATED = "control.agent_terminated"
    # #15907: the periodic heartbeat switched on or off for one agent.
    CONTROL_AGENT_HEARTBEAT_SET = "control.agent_heartbeat_set"
    CONTROL_SPRINT_PAUSED = "control.sprint_paused"
    CONTROL_SPRINT_RESUMED = "control.sprint_resumed"
    CONTROL_COMPANY_PAUSED = "control.company_paused"
    CONTROL_COMPANY_RESUMED = "control.company_resumed"

    # Heartbeat / run
    HEARTBEAT_STARTED = "heartbeat.started"
    HEARTBEAT_COMPLETED = "heartbeat.completed"
    HEARTBEAT_FAILED = "heartbeat.failed"

    # Adapter
    ADAPTER_RUN_STARTED = "adapter_run.started"
    ADAPTER_RUN_COMPLETED = "adapter_run.completed"
    ADAPTER_RUN_FAILED = "adapter_run.failed"

    # Budget (#21212): a dispatch the gate refused because the agent's budget is exhausted.
    BUDGET_DISPATCH_REFUSED = "budget.dispatch_refused"

    # Notification
    NOTIFICATION_SENT = "notification.sent"

    # Template library (#20101: services/template.py named these before they existed)
    TEMPLATE_PUBLISHED = "template.published"
    TEMPLATE_IMPORTED = "template.imported"

    # Smaller services (#20101): API keys, routines, review gate policies, work products.
    API_KEY_ISSUED = "api_key.issued"  # pragma: allowlist secret — event-name string, not a credential
    API_KEY_REVOKED = "api_key.revoked"  # pragma: allowlist secret — event-name string, not a credential
    ROUTINE_CREATED = "routine.created"
    ROUTINE_UPDATED = "routine.updated"
    ROUTINE_ARCHIVED = "routine.archived"
    ROUTINE_RUN_RECORDED = "routine.run_recorded"
    REVIEW_GATE_POLICY_CREATED = "review_gate_policy.created"
    REVIEW_GATE_POLICY_UPDATED = "review_gate_policy.updated"
    REVIEW_GATE_POLICY_DELETED = "review_gate_policy.deleted"
    WORK_PRODUCT_CREATED = "work_product.created"
    BACKLOG_REORDERED = "backlog.reordered"
    BUDGET_PROVISIONED = "budget.provisioned"
    BUDGET_LIMIT_UPDATED = "budget.limit_updated"

    # Company OS (#20101): processes, workflow graphs, role skills and the CEO designation. The workflow
    # values are the strings WorkflowService already writes ("workflow.updated"/"workflow.deleted").
    PROCESS_CREATED = "process.created"
    PROCESS_UPDATED = "process.updated"
    PROCESS_DELETED = "process.deleted"
    WORKFLOW_CREATED = "workflow.created"
    WORKFLOW_UPDATED = "workflow.updated"
    WORKFLOW_DELETED = "workflow.deleted"
    WORKFLOW_GRAPH_REPLACED = "workflow.graph_replaced"
    ROLE_SKILL_GRANTED = "role_skill.granted"
    ROLE_SKILL_REVOKED = "role_skill.revoked"
    COMPANY_CEO_SET = "company_ceo.set"
    COMPANY_CEO_CLEARED = "company_ceo.cleared"
    COMPANY_CEO_RETIRED = "company_ceo.retired"


class WorkflowStatus(str, Enum):
    """Lifecycle of a workflow *definition* (#14210).

    A new axis, not a duplicate of an existing one — ``LLCRunStatus`` describes a
    single *execution*, while a workflow definition can sit ``PLANNED`` having
    never run, or stay ``RUNNING`` across many runs. #14263 is the umbrella for
    telling a genuine axis apart from a fork; this is the former, and it is
    deliberately small so it does not grow into a second run vocabulary.

    Before this existed ``Workflow.status`` was a bare ``String(50)`` that the
    Redis backfill populated from ``current_step`` — i.e. a *step name* stored in
    a *status* column. That is the same untyped-discriminator defect as #13937,
    whose cost was #13954: a Kanban swimlane filtering on a value the backend
    never wrote, which matched nothing for months.
    """

    PLANNED = "planned"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
