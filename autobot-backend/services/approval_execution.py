# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Post-approval execution registry (#17038, #17039, #17043, #17141).

An approval gate only decides yes/no; it has no idea what "yes" should DO.
An owning service that wants its own action gated -- propose it, execute
only once a human approves -- registers a handler here, keyed by
``Approval.context["action"]``, the same way ``services.orphan_storage``
lets a data-owning module register its own detector (#17038's "detection
lives with the owner of the data", extended to execution). Nothing in the
approval-gate layer needs to know what any action does; it only dispatches.

A handler failure is reported, never left to crash the approve() response and
never allowed to undo the approval decision itself -- the human's "yes"
already happened and stays recorded.

#17141: recording that outcome is THIS module's job, not each handler's.
Before this, three paths left the approval reading APPROVED with nothing
durable to show it: a handler raising, an action naming no registered
handler (indistinguishable from a deployment that never imported the module
that would have registered one -- a real defect, not a no-op), and a
handler's own early return on a malformed context. A handler that writes its
own success trail (as ``orphan_storage_cleanup_action.py`` does) still relies
on the dispatcher to catch everything that stops it getting there; a handler
is never the sole owner of its own failure recording, so a future action
registered by someone else inherits this without having to remember it.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Awaitable, Callable

from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_attribution import current_plugin, record_reversal
from autobot_shared.plugin_sdk.hooks import is_package_running, refresh_plugin_activity
from autobot_shared.security.safe_response import safe_error_reason
from models.approval import ApprovalComment, ApprovalStatus
from services.approval_action_facts import blocked_reason
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: ``Approval.context`` key that marks an approval as spent; the one definition every single-use claim shares.
CONSUMED_KEY = "consumed_at"

#: The one event published after an approved action ran (#21946). Payload: ``approval_id``, ``outcome``, ``reason``.
COMPLETION_EVENT = "approval_action_completed"
OUTCOME_DONE = "done"
OUTCOME_REFUSED = "refused"
OUTCOME_FAILED = "failed"
#: Fixed reason codes -- the only explanation a client is given; the detail stays in the approval's comment trail.
REASON_ACTION_NOT_ALLOWED = "action_not_allowed"
REASON_NO_HANDLER = "no_handler"
REASON_REFUSED = "refused"
REASON_HANDLER_ERROR = "handler_error"
REASON_CANCELLED = "cancelled"


class ActionRefused(ValueError):
    """Raised by a handler that deliberately declined to act (scope, decider or count check), as opposed to failing.

    A ``ValueError`` so every existing ``except ValueError`` keeps working; the dispatcher reports it as ``refused``.
    """


class ActionBlocked(HTTPException):
    """Approval refused before it is stored: the action can no longer run (#24664). Carries a fixed code only."""

    def __init__(self, code: str) -> None:
        super().__init__(status_code=409, detail={"blocked_reason": code})


#: How the comment on an approval whose action did not complete begins and reads; the outcome list selects on it.
NOT_COMPLETED_COMMENT = "Post-approval action %did not complete%"
#: Set by a handler that returns after doing less than was approved, instead of raising.
_NOT_DONE_ATTR = "_action_not_done"
#: The failure reason recorded for such a handler; the outcome list tells it from a failed one by it.
NOT_DONE_REASON = "the action reported that it did not run to completion"


def note_not_done(approval: "Approval") -> None:
    """A handler's word that the approved action did not run to completion (#24664)."""
    setattr(approval, _NOT_DONE_ATTR, True)


class ActionUnavailable(ActionRefused):
    """An approval nothing here may run: it stays pending, and rejecting it stays possible (#23844)."""

    @property
    def public_detail(self) -> str:
        return str(self)


PostApprovalAction = Callable[["Approval", "AsyncSession"], Awaitable[None]]
DecisionReview = Callable[["Approval", "AsyncSession"], Awaitable[bool]]

_REGISTRY: dict[str, PostApprovalAction] = {}

#: source -> handler that continues the work a decided approval was blocking (#13421).
#: Distinct from ``_REGISTRY``: that dispatches on ``context["action"]`` and runs only on
#: APPROVE; this dispatches on ``Approval.source`` and runs on EVERY decision, because a
#: rejected tool call must also unblock the agent loop waiting on it. The handler reads
#: ``approval.status`` to tell which.
_RESUME_HANDLERS: dict[str, PostApprovalAction] = {}

#: action -> handler run when a gate naming that action ends WITHOUT approval (rejected, expired or withdrawn),
#: so what the proposal held back (e.g. a fact withheld from search, #22384) is released. Registered in the same
#: call as the executor; see ``register_post_approval_action(on_declined=...)``.
_DECLINED_HANDLERS: dict[str, PostApprovalAction] = {}
_DECLINED_STATUSES = frozenset(
    {ApprovalStatus.REJECTED.value, ApprovalStatus.EXPIRED.value, ApprovalStatus.WITHDRAWN.value}
)

#: action -> the production module that PROPOSES it (#17315). Registered in
#: the same call as the handler, so the two halves of a gate cannot drift
#: apart: an action with an executor and no proposer is unreachable, which
#: is how the orphan-storage gate shipped dead.
_PROPOSERS: dict[str, str] = {}

#: action -> who may decide it, checked in the decision's own transaction (#18978). A handler runs after the
#: commit, so its refusal could only record a comment beside an approval that already reads approved.
_DECISION_REVIEWS: dict[str, DecisionReview] = {}

#: The ``audit_log`` operation every dispatcher-recorded failure shares,
#: regardless of which action failed -- the action name is in ``resource``.
_AUDIT_OPERATION = "approval.post_action_failed"


#: Actions only a server-side proposer may create (#18430). A public create route would let a caller write the
#: approval's payload AND its requester, which defeats any rule about who may decide it.
_SERVER_ONLY: set[str] = set()

#: Actions whose approval needs the admin role on top of an interactive human (#20046, owner ruling 2026-11-06):
#: approving the deletion of a stored credential is an admin decision, not any signed-in person's.
_ADMIN_ONLY: set[str] = set()

#: ``("action" | "resume", name)`` -> the package that registered it (#23844). It outlives the package: the name stays
#: that package's, and an approval naming it stays frozen, until the base registers the name itself.
#: This, and the limits it stands for, last for the process: one that never loaded the package has none of them,
#: so it approves nothing of that package's (:func:`unapprovable_reason`).
_PACKAGE_OWNERS: dict[tuple[str, str], str] = {}
_PACKAGE_NOT_ENABLED = "the package that registered it is not enabled"
_NOT_APPROVABLE_NOT_LOADED = (
    "nothing loaded here handles this action, so it cannot be approved: load the package that proposes it, "
    "or reject the request"
)
_NOT_APPROVABLE_NOT_ENABLED = f"{_PACKAGE_NOT_ENABLED}, so it cannot be approved: enable it, or reject the request"


def _claim_name(kind: str, name: str, *, taken: bool) -> None:
    """Record the package registering *name*, so its handlers are removed when it is unloaded (#23844).

    Raises:
        PermissionError: a package registers a name the base or another package holds.
    """
    owner, key = current_plugin(), (kind, name)
    if owner is None:
        if _PACKAGE_OWNERS.pop(key, None) is not None and kind == "action":
            _DECLINED_HANDLERS.pop(name, None)  # the package's own, which the base's registration may not replace
            _DECISION_REVIEWS.pop(name, None)
        return
    holder = _PACKAGE_OWNERS.get(key)
    if holder != owner and (holder is not None or taken):
        raise PermissionError(f"package {owner!r} cannot register the {kind} {name!r}: it is already held")
    _PACKAGE_OWNERS[key] = owner
    record_reversal(owner, _remove_package_handlers)


def _remove_package_handlers(owner: str) -> None:
    """Forget the handlers of an unloaded package; who may decide or create its approvals stays as declared."""
    for (kind, name), holder in _PACKAGE_OWNERS.items():
        if holder == owner:
            for store in (_RESUME_HANDLERS,) if kind == "resume" else (_REGISTRY, _PROPOSERS, _DECLINED_HANDLERS):
                store.pop(name, None)


async def _package_off(kind: str, name: str) -> bool:
    """Whether *name* was registered by a package that is not enabled now, so its handler does not run (#23844).

    Such an action cannot be approved either, so its decider check does not run (:func:`unapprovable_reason`).
    """
    if (kind, name) not in _PACKAGE_OWNERS:
        return False
    await refresh_plugin_activity()
    owner = _PACKAGE_OWNERS.get((kind, name))
    return owner is not None and not is_package_running(owner)


#: Attribute carrying the VERIFIED decider's user id from the decision route to the handler. Never persisted and
#: never parsed from ``decided_by_user``, which is a display name on one route and a different shape on the other.
_DECIDER_ATTR = "_verified_decider_id"


async def add_system_comment(approval: "Approval", session: "AsyncSession", body: str) -> None:
    """Append one ``system`` comment to *approval* and commit it: an action handler's own trail."""
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


async def refuse_if_blocked(approval: "Approval", session: "AsyncSession", decider: "uuid.UUID | None") -> None:
    """Refuse, and audit the refusal, where the action can no longer run.

    The audit entry is written by the audit logger, not in the caller's session, so the rollback that follows
    the refusal leaves it in place.
    """
    code = await blocked_reason(approval, session)
    if not code:
        return
    await audit_log(
        AuditAction.APPROVAL_APPROVE,
        result="denied",
        durable=True,
        user_id=str(decider) if decider else None,
        resource=f"approval:{approval.id}",
        details={"approval_id": str(approval.id), "reason": code},
    )
    raise ActionBlocked(code)


async def unapprovable_code(action: object) -> str | None:
    """The fixed code for why an approval naming *action* cannot be approved here, or None (#20487).

    Who may approve is known only from the loaded registration: without it, nobody does (#23844).
    """
    if not isinstance(action, str) or not action:
        return None
    if action not in _REGISTRY:
        return "action_not_loaded"
    return "package_not_enabled" if await _package_off("action", action) else None


async def unapprovable_reason(action: object) -> str | None:
    """:func:`unapprovable_code` in the words a refusal carries; one naming no action can be approved."""
    code = await unapprovable_code(action)
    if code is None:
        return None
    return _NOT_APPROVABLE_NOT_LOADED if code == "action_not_loaded" else _NOT_APPROVABLE_NOT_ENABLED


async def review_decision(approval: "Approval", session: "AsyncSession", decider: "uuid.UUID | None") -> bool:
    """Check that the action can still run, then who decides it; True for a flagged self-approval.

    A refusal raises, and the caller rolls back so the approval stays pending for someone who may decide it.
    An approval naming no reviewed action passes unflagged; one naming an action that is not loaded or whose
    package is not enabled is refused (:class:`ActionUnavailable`).
    """
    set_verified_decider(approval, decider)
    action = (approval.context or {}).get("action")
    if reason := await unapprovable_reason(action):
        raise ActionUnavailable(reason)
    await refuse_if_blocked(approval, session, decider)
    review = _DECISION_REVIEWS.get(action) if isinstance(action, str) else None
    return await review(approval, session) if review is not None else False


def is_server_only_action(action: object) -> bool:
    """Whether *action* may be created only by its own server-side proposer, never through a create route."""
    return isinstance(action, str) and action in _SERVER_ONLY


def action_needs_elevated_approver(action: object) -> bool:
    """Whether approving *action* needs the admin role (#20046)."""
    return isinstance(action, str) and action in _ADMIN_ONLY


def action_has_review(action: object) -> bool:
    """Whether *action* has its own review of who decides it, so the role alone does not settle that."""
    return isinstance(action, str) and action in _DECISION_REVIEWS


def admin_only_actions() -> list[str]:
    """Every action only an admin may approve; their requests are shown to admins only (#24170)."""
    return sorted(_ADMIN_ONLY)


def set_verified_decider(approval: "Approval", user_id: "uuid.UUID | None") -> None:
    """Record, for this decision only, the id of the authenticated person who decided *approval*."""
    setattr(approval, _DECIDER_ATTR, user_id)


def verified_decider(approval: "Approval") -> "uuid.UUID | None":
    """The authenticated decider's user id, or ``None`` when the route did not supply one (the handler refuses)."""
    return getattr(approval, _DECIDER_ATTR, None)


#: action -> the ``context`` keys that are free text the action IGNORES. Every other key of an approval that names
#: a registered action is what a human reviewed and is frozen: resubmitting after a revision request may not change
#: it, or the human would approve something other than what they looked at (#17349).
_FREE_TEXT_KEYS: dict[str, frozenset[str]] = {}
#: The context key a body-supplied requester is kept under (#20521): display only, so a resubmit never changes
#: the reviewed meaning by adding, dropping or editing it.
REQUESTED_LABEL_KEY = "requested_label"
_DISPLAY_ONLY_KEYS = frozenset({REQUESTED_LABEL_KEY})


def context_change_violation(old: "dict | None", new: "dict | None") -> str | None:
    """What a resubmit may NOT change, or ``None``: the action, and every reviewed field of a registered action.

    An approval that names no action carries no executable meaning, so its context may change freely.
    """
    old, new = old or {}, new or {}
    if old.get("action") != new.get("action"):
        return "context.action"
    action = old.get("action")
    if action not in _REGISTRY and ("action", action) not in _PACKAGE_OWNERS:
        return None
    free = _FREE_TEXT_KEYS.get(action, frozenset())
    for key in sorted((set(old) | set(new)) - free - _DISPLAY_ONLY_KEYS):
        if old.get(key) != new.get(key):
            return f"context.{key}"
    return None


def register_post_approval_action(
    action: str,
    handler: PostApprovalAction,
    *,
    proposed_by: str,
    server_only: bool = False,
    admin_only: bool = False,
    free_text_keys: "frozenset[str]" = frozenset(),
    review: "DecisionReview | None" = None,
    on_declined: "PostApprovalAction | None" = None,
) -> None:
    """Register *handler* to run when an approved gate's context names *action*.

    *on_declined* runs instead when the gate is rejected, expires or is withdrawn; see
    :func:`release_declined_action`.

    *proposed_by* is the dotted path of the production module that creates
    such an approval (e.g. ``"api.admin_orphan_storage"``). It is required
    and verified, not documentation: #17315 found this registry holding one
    action whose only ``context["action"]`` producer was the registering
    module itself, so an admin could never propose the one deletion the
    owner rule (#17038) requires to be proposed. Declaring the proposer
    here lets ``approval_execution_proposer_test.py`` check every registered
    action against a real entry point, so the next action cannot land
    unreachable the same way.

    *review* refuses a decider before the decision commits; see :func:`review_decision`.
    """
    if not action or not action.strip():
        raise ValueError("a post-approval action needs a non-empty name")
    if not proposed_by or not proposed_by.strip():
        raise ValueError(f"action {action!r} must name the production module that proposes it (#17315)")
    _claim_name("action", action, taken=action in _REGISTRY)
    _REGISTRY[action] = handler
    _PROPOSERS[action] = proposed_by.strip()
    if server_only:
        _SERVER_ONLY.add(action)
    if admin_only:
        _ADMIN_ONLY.add(action)
    _FREE_TEXT_KEYS[action] = frozenset(free_text_keys)
    if review is not None:
        _DECISION_REVIEWS[action] = review
    if on_declined is not None:
        _DECLINED_HANDLERS[action] = on_declined


def register_resume_handler(source: str, handler: PostApprovalAction) -> None:
    """Register *handler* to resume the work behind a decided approval of *source* (#13421).

    Runs after the decision commits, for approved, rejected and revision-requested alike, and
    only for an approval that carries a ``resume_ref``. Failures are recorded, never raised.
    """
    if not source or not source.strip():
        raise ValueError("a resume handler needs a non-empty source")
    _claim_name("resume", source, taken=source in _RESUME_HANDLERS)
    _RESUME_HANDLERS[source] = handler


def is_registered_resume_source(source: str) -> bool:
    """Whether *source* has a resume handler -- the creation-time check for ``resume_ref``."""
    return source in _RESUME_HANDLERS


def is_registered_action(action: str) -> bool:
    """Whether *action* has a handler -- the creation-time check (#17315).

    ``POST /approval-gates`` calls this to refuse an unknown action while
    it is still only a request. Catching it at approval time instead
    leaves the only remaining option: telling a human who already said yes
    that nothing happened.
    """
    return action in _REGISTRY


def registered_action_proposers() -> dict[str, str]:
    """Every registered action mapped to the module that proposes it (#17315)."""
    return dict(_PROPOSERS)


async def run_post_approval_actions(
    approval: "Approval", session: "AsyncSession", *, only: "frozenset[str] | None" = None
) -> None:
    """Dispatch on ``approval.context["action"]``, then publish the one completion event (#21946).

    ``only`` restricts a CALLER to a named set of actions (#18430): an action outside it is not run and leaves a
    durable comment saying so. The LLC decide route passes it, because that route's approvals are self-created
    with arbitrary payloads (#17161).

    Called only after the transition to APPROVED already committed -- see
    ``ApprovalGateService.approve()`` -- so nothing here can prevent or roll
    back the approval decision itself. Every way execution can fail to reach
    a handler's own success recording is caught here and recorded as a
    durable anomaly instead (#17141) -- the caller of ``approve()`` never
    sees this raised. Every path that runs an action passes here, so the completion event is published from
    this one place, after the action and its failure trail, never per action.
    """
    action = (approval.context or {}).get("action")
    if not action:
        return
    try:
        outcome, reason = await _dispatch_action(approval, session, action, only)
    except asyncio.CancelledError:
        # a cancelled action is a failed one to every client waiting on it; the cancel still propagates
        await asyncio.shield(_publish_completion(approval, OUTCOME_FAILED, REASON_CANCELLED))
        raise
    await _publish_completion(approval, outcome, reason)


async def _dispatch_action(
    approval: "Approval", session: "AsyncSession", action: str, only: "frozenset[str] | None"
) -> tuple[str, str | None]:
    """Run the handler for *action*; returns ``(outcome, reason_code)`` and records any failure trail."""
    if only is not None and action not in only:
        await _record_dispatch_failure(
            approval, session, action=action, reason="this decision route runs only its allowed actions (#17161)"
        )
        return OUTCOME_REFUSED, REASON_ACTION_NOT_ALLOWED
    handler = _REGISTRY.get(action)
    if handler is None:
        return await _no_handler(approval, session, action)
    if await _package_off("action", action):
        logger.error("Approved action %r belongs to a package that is not enabled (approval %s)", action, approval.id)
        await _record_dispatch_failure(approval, session, action=action, reason=_PACKAGE_NOT_ENABLED)
        return OUTCOME_FAILED, REASON_NO_HANDLER
    return await _run_handler(handler, approval, session, action)


async def _no_handler(approval: "Approval", session: "AsyncSession", action: str) -> tuple[str, str]:
    logger.error("Approved action %r has no registered handler for approval %s", action, approval.id)
    await _record_dispatch_failure(
        approval,
        session,
        action=action,
        reason=f"no handler registered for action {action!r} -- the module that registers it may not be loaded",
    )
    return OUTCOME_FAILED, REASON_NO_HANDLER


async def _run_handler(
    handler: PostApprovalAction, approval: "Approval", session: "AsyncSession", action: str
) -> tuple[str, str | None]:
    """A handler that raises, and one that says it did not finish (``note_not_done``), both leave the trail."""
    try:
        await handler(approval, session)
    except Exception as exc:
        logger.exception("Post-approval action %r failed for approval %s", action, approval.id)
        await _record_dispatch_failure(approval, session, action=action, reason=safe_error_reason(exc))
        if isinstance(exc, ActionRefused):
            return OUTCOME_REFUSED, REASON_REFUSED
        return OUTCOME_FAILED, REASON_HANDLER_ERROR
    if getattr(approval, _NOT_DONE_ATTR, None) is True:
        await _record_dispatch_failure(approval, session, action=action, reason=NOT_DONE_REASON)
        return OUTCOME_REFUSED, REASON_REFUSED
    return OUTCOME_DONE, None


async def _publish_completion(approval: "Approval", outcome: str, reason: str | None) -> None:
    """Tell every client the approved action finished: ``approval_id``, the outcome and a fixed reason code only.

    Never carries exception text, paths or any id but ``approval_id``. A publish failure is logged, never raised: the
    action already ran and its trail is recorded.
    """
    try:
        from events.bus import PersistStrategy, publish_event

        await publish_event(
            "global",
            event_type=COMPLETION_EVENT,
            payload={"approval_id": str(approval.id), "outcome": outcome, "reason": reason},
            persist=PersistStrategy.BOTH,
        )
    except Exception as exc:
        logger.warning("Failed to publish %s for approval %s: %s", COMPLETION_EVENT, approval.id, type(exc).__name__)


async def resume_decided_approval(approval: "Approval", session: "AsyncSession") -> None:
    """Continue the work behind a decided approval via its source's resume handler (#13421).

    A no-op for an approval with no ``resume_ref``. A ``resume_ref`` whose source has no handler
    is recorded as an anomaly exactly like an unregistered action (#17141) -- never raised, and
    never undoing the decision already committed.
    """
    source, ref = getattr(approval, "source", None), getattr(approval, "resume_ref", None)
    if not source or not ref:
        return
    handler = _RESUME_HANDLERS.get(source)
    if handler is None:
        logger.error("Approval %s has resume_ref but source %r has no resume handler", approval.id, source)
        await _record_dispatch_failure(
            approval, session, action=f"resume:{source}", reason=f"no resume handler registered for source {source!r}"
        )
        return
    if await _package_off("resume", source):
        await _record_dispatch_failure(approval, session, action=f"resume:{source}", reason=_PACKAGE_NOT_ENABLED)
        return
    try:
        await handler(approval, session)
    except Exception as exc:
        logger.exception("Resume of approval %s (source %r) failed", approval.id, source)
        await _record_dispatch_failure(approval, session, action=f"resume:{source}", reason=safe_error_reason(exc))


async def release_declined_action(approval: "Approval", session: "AsyncSession") -> None:
    """Run the ``on_declined`` handler of a gate that ended rejected, expired or withdrawn (#22384).

    A no-op for any other status (a revision request keeps the proposal alive) and for an action with no
    handler, unless its package is unloaded, which is recorded. Like the post-approval dispatch it never raises:
    the decision is already committed.
    """
    action = (approval.context or {}).get("action")
    handler = _DECLINED_HANDLERS.get(action) if isinstance(action, str) else None
    if approval.status not in _DECLINED_STATUSES:
        return
    if handler is None:
        if isinstance(action, str) and action not in _REGISTRY and ("action", action) in _PACKAGE_OWNERS:
            reason = "the package that registered it is not loaded, so anything it held back is not released"
            await _record_dispatch_failure(approval, session, action=f"declined:{action}", reason=reason)
        return
    if await _package_off("action", action):
        reason = f"{_PACKAGE_NOT_ENABLED}, so anything it held back is not released"
        await _record_dispatch_failure(approval, session, action=f"declined:{action}", reason=reason)
        return
    try:
        await handler(approval, session)
    except Exception as exc:
        logger.exception("Declined-action handler %r failed for approval %s", action, approval.id)
        await _record_dispatch_failure(approval, session, action=f"declined:{action}", reason=safe_error_reason(exc))


async def _record_dispatch_failure(approval: "Approval", session: "AsyncSession", *, action: str, reason: str) -> None:
    """Write the durable trail a handler never reached: an ApprovalComment and an audit_log entry.

    Never raises: a failure recording a failure must not ALSO take down
    ``approve()``'s response, the same guarantee the dispatch itself gives.
    *reason* must already be safe to show a reviewer -- callers pass it
    through :func:`safe_error_reason`, never a bare ``str(exc)``, since an
    exception's own text can carry a host filesystem path (#17039 review).
    """
    try:
        session.add(
            ApprovalComment(
                approval_id=approval.id,
                author="system",
                author_type="system",
                body=f"Post-approval action {action!r} did not complete: {reason}",
            )
        )
        await session.commit()
        await audit_log(
            _AUDIT_OPERATION,
            result="error",
            user_id=getattr(approval, "decided_by_user", None),
            resource=action,
            details={"approval_id": str(approval.id), "reason": reason},
        )
    except Exception:
        logger.exception(
            "Failed to record the post-approval failure trail itself for approval %s, action %r",
            approval.id,
            action,
        )
