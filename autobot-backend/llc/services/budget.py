# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC per-agent budget service (GH#8215).

Provides cost ingest with atomic DB update, hard-stop via BudgetExhausted,
and soft alert via Redis publish on threshold crossing.

GH#6630: integrates AgentBudgetTracker (SharedRuntimeBag-backed) so all
uvicorn workers share live budget state without extra DB round-trips.
"""

import json
import logging
import uuid
from decimal import Decimal
from typing import Any, Optional, Tuple

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.ids import time_ordered_id
from autobot_shared.local_models import is_local_model
from autobot_shared.redis_client import get_async_redis_client
from llc.config import DEFAULT_BUDGET_LIMIT
from llc.exceptions import BudgetExhausted, CostEventAlreadyRecorded, UnpricedModel, WorkItemNotInCompany
from llc.models.budget import DEFAULT_BUDGET_ALERT_THRESHOLD, LLCAgentBudget, token_limit_blocks
from llc.models.company_os_cost import COST_EVENT_IDEMPOTENCY_INDEX, CompanyOsCostEvent
from llc.models.enums import ActivityEventType
from llc.models.work_item import LLCWorkItem

from .actor import audit, resolve_actor
from .agent_budget_tracker import AgentBudgetState, AgentBudgetTracker
from .base import LLCServiceBase
from .budget_idempotency import charge_once

logger = logging.getLogger(__name__)

#: The constraint a cost event breaks when its work item no longer exists (``CompanyOsCostEvent.work_item_id``).
WORK_ITEM_FK = "fk_company_os_cost_events_work_item"

#: Postgres sqlstate of a unique-constraint violation.
UNIQUE_VIOLATION_SQLSTATE = "23505"

_tracker = AgentBudgetTracker()  # noqa: SRB001 — canonical SharedRuntimeBag consumer


def limit_snapshot(row: LLCAgentBudget) -> dict:
    """The limit fields of a budget row as JSON-safe text, for an activity row's before/after (#20101)."""
    fields = ("budget_mode", "budget_limit", "token_limit", "alert_threshold")
    return {f: None if getattr(row, f, None) is None else str(getattr(row, f)) for f in fields}


def _default_budget_row(agent_id: str, company_id: str, limit: Decimal) -> LLCAgentBudget:
    """An unsaved dollar-mode budget row with nothing spent."""
    return LLCAgentBudget(
        id=time_ordered_id(),
        company_id=company_id,
        agent_id=agent_id,
        budget_mode="dollars",
        budget_limit=limit,
        budget_spent=Decimal("0"),
        tokens_spent=0,
        alert_threshold=DEFAULT_BUDGET_ALERT_THRESHOLD,
    )


def _for_agent(agent_id: str, company_id: str):
    """Select one agent's budget row, scoped to its company.

    Every lookup goes through this rather than filtering on ``agent_id`` alone.
    The slug is unique per company, not globally (#15812), so a bare
    ``WHERE agent_id = :slug`` returns *whichever* company's row the database
    happens to hold — and reads, writes and spend enforcement would all cross
    the tenant boundary silently, because the query still returns exactly one
    row and nothing looks wrong.
    """
    return select(LLCAgentBudget).where(
        LLCAgentBudget.agent_id == agent_id,
        LLCAgentBudget.company_id == company_id,
    )


async def _record_event(
    session: AsyncSession,
    agent_id: str,
    company_id: str,
    work_item_id: Optional[str],
    usage: tuple,
    idempotency_key: Optional[str] = None,
) -> None:
    """Add the per-event cost row (#16016); a work item must be in ``company_id``.

    Refuses rather than recording unattributed: a caller that names an item and gets
    a ``200`` believes the cost landed on it. Unknown and foreign ids are
    indistinguishable on purpose, so the refusal does not confirm another company's id.
    """
    item_id = None
    if work_item_id is not None:
        try:
            item_id = uuid.UUID(str(work_item_id))
        except ValueError:
            raise WorkItemNotInCompany(work_item_id) from None
        owner = (
            await session.execute(select(LLCWorkItem.company_id).where(LLCWorkItem.id == item_id))
        ).scalar_one_or_none()
        if owner is None or str(owner) != str(company_id):
            raise WorkItemNotInCompany(work_item_id)
    model, tokens_in, tokens_out, cost = usage
    event = CompanyOsCostEvent(
        company_id=uuid.UUID(str(company_id)),
        agent_id=agent_id,
        work_item_id=item_id,
        model=model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost=cost,
        idempotency_key=idempotency_key,
    )
    if item_id is None and idempotency_key is None:
        session.add(event)
    else:
        await _add_event(session, event, work_item_id)


async def _add_event(session: AsyncSession, event: CompanyOsCostEvent, work_item_id: Optional[str]) -> None:
    """Insert the event now, so an item deleted since the ownership check is a refusal, not a 500 later (#20168).

    The foreign key would otherwise fail on the caller's next statement. The add and flush sit in one savepoint,
    so a refusal leaves the caller's transaction usable. Only that foreign key is mapped; any other integrity
    error is a real fault and propagates.
    """
    try:
        async with session.begin_nested():
            session.add(event)
            await session.flush()
    except IntegrityError as exc:
        if event.idempotency_key is not None and _is_key_violation(exc):
            raise CostEventAlreadyRecorded(event.idempotency_key) from None
        if WORK_ITEM_FK not in str(exc.orig):
            raise
        logger.info("cost event refused: work item %s was deleted after the ownership check", work_item_id)
        raise WorkItemNotInCompany(work_item_id) from None


def _is_key_violation(exc: IntegrityError) -> bool:
    """The unique (company, agent, key) row was already written.

    Postgres reports sqlstate 23505 and names the index; only a driver that gives no sqlstate (SQLite) is matched
    by the message, where the column name stands in for the index name.
    """
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(getattr(exc.orig, "__cause__", None), "sqlstate", None)
    message = str(exc.orig)
    if sqlstate:
        return sqlstate == UNIQUE_VIOLATION_SQLSTATE and COST_EVENT_IDEMPOTENCY_INDEX in message
    return COST_EVENT_IDEMPOTENCY_INDEX in message or "idempotency_key" in message


async def _stored_cost(session: AsyncSession, agent_id: str, company_id: str, key: str) -> Optional[Decimal]:
    """The cost already recorded for (company, agent, key) -- what a repeat is told -- or None."""
    row = await session.execute(
        select(CompanyOsCostEvent.cost).where(
            CompanyOsCostEvent.company_id == uuid.UUID(str(company_id)),
            CompanyOsCostEvent.agent_id == agent_id,
            CompanyOsCostEvent.idempotency_key == key,
        )
    )
    cost = row.scalar_one_or_none()
    return None if cost is None else Decimal(str(cost))


async def _cost_when_priced(model: str, agent_id: str, tokens_in: int, tokens_out: int) -> Decimal:
    """``_cost_of``, reading the price list first if this worker has none yet: the event comes only once (#24192)."""
    if not is_local_model(model):
        from llm_shared.pricing.sync_cache import refresh_if_cold  # noqa: PLC0415 -- deferred as in _cost_of

        await refresh_if_cold()
    return _cost_of(model, agent_id, tokens_in, tokens_out)


def _cost_of(model: str, agent_id: str, tokens_in: int, tokens_out: int) -> Decimal:
    """Dollar cost of one call; ``UnpricedModel`` if it cannot be priced (moved out of ``ingest_cost_event``)."""
    if is_local_model(model):
        # #16316: free by construction -- a local model was never going to
        # appear in a hosted-API price catalogue, and that absence is not
        # the same fact as "nobody has priced this yet". Checked before the
        # cache is consulted at all, so a cold or unpopulated snapshot can
        # never affect a local model's cost.
        return Decimal("0")
    # Deferred (#21596): llm_shared's package init probes PyTorch/CUDA, and this
    # module is reached at llc.scheduler package import (Celery registration).
    from llm_shared.pricing.sync_cache import (  # noqa: PLC0415 -- keeps llm_shared out of scheduler import
        PricingCacheCold,
        get_cached_price,
    )

    try:
        pricing = get_cached_price(model)
    except PricingCacheCold:
        # #16316: the local mirror has not completed its first read from
        # Redis yet. "Cannot compute right now" and "genuinely unpriced"
        # both mean the same thing to a caller -- refuse, do not guess --
        # so both raise the same exception; only the log line differs,
        # because this one is transient and the other is not.
        logger.warning(
            "ingest_cost_event: pricing cache cold for model=%r agent=%s -- refusing rather than guessing",
            model,
            agent_id,
        )
        raise UnpricedModel(model=model, agent_id=agent_id) from None
    if pricing is None:
        # #15860: this used to log and charge zero. A cost of 0 and a cost
        # that could not be computed are the same number, and only one of
        # them is a fact -- so an unpriced model made dollar budgets
        # silently inapplicable rather than visibly broken.
        raise UnpricedModel(model=model, agent_id=agent_id)
    return Decimal(str((tokens_in * pricing.input_per_1m + tokens_out * pricing.output_per_1m) / 1_000_000))


async def _persist_then_stop(session: AsyncSession, stop: BudgetExhausted) -> None:
    """Commit the spend just recorded, then raise the hard stop (#20202).

    The overrun already happened; every caller rolls back on an exception, which
    would erase the cost event and counter update for it.
    """
    await session.commit()
    raise stop


class BudgetService(LLCServiceBase):
    """Per-agent budget enforcement: cost ingest, hard stop, soft alert."""

    @staticmethod
    async def invalidate_cache(agent_id: str, company_id: str) -> None:
        """Drop the tracker cache for an agent after its limits/mode change."""
        await _tracker.invalidate(company_id, agent_id)

    async def provision_budget(
        self,
        session: AsyncSession,
        agent_id: str,
        company_id: str,
        budget_limit: Optional[Decimal] = None,
        *,
        actor_user_id: Optional[str] = None,
    ) -> Tuple[LLCAgentBudget, bool]:
        """Create a default LLCAgentBudget row for an agent if one does not exist (GH#9901).

        A new row writes ``budget.provisioned`` in the caller's transaction (#20101); no actor is the system's act.

        Idempotent: if a row already exists, returns it with ``created=False``.
        Returns ``(row, created)`` where ``created`` is True only for new rows.
        """
        existing = (await session.execute(_for_agent(agent_id, company_id))).scalar_one_or_none()
        if existing is not None:
            logger.debug("Budget row already exists for agent %s — skipping provision", agent_id)
            return existing, False

        limit = budget_limit if budget_limit is not None else DEFAULT_BUDGET_LIMIT
        row = _default_budget_row(agent_id, company_id, limit)
        session.add(row)
        try:
            async with session.begin_nested():
                await session.flush()
        except IntegrityError:
            # Concurrent provision won the race — re-select and return existing row.
            existing = (await session.execute(_for_agent(agent_id, company_id))).scalar_one_or_none()
            logger.debug("Race on provision_budget for agent %s — returning existing row", agent_id)
            return existing, False

        await self._audit_budget(session, row, ActivityEventType.BUDGET_PROVISIONED, actor_user_id, None)
        logger.info("Provisioned budget for agent %s (company=%s limit=%s)", agent_id, company_id, limit)
        return row, True

    async def _audit_budget(
        self,
        session: AsyncSession,
        row: LLCAgentBudget,
        event: ActivityEventType,
        actor_user_id: Optional[str],
        before: Optional[dict],
    ) -> None:
        """One budget-mutation row in the caller's transaction; a failed write fails the change (#20101)."""
        who = resolve_actor(user_id=actor_user_id)
        await audit(
            self.activity_log,
            session,
            company_id=str(row.company_id),
            actor_type=who.type,
            actor_id=who.id,
            event_type=event,
            entity_type="agent_budget",
            entity_id=str(row.id),
            before=before,
            after=limit_snapshot(row),
            metadata=who.metadata({"agent_id": row.agent_id}),
        )

    async def audit_limit_update(
        self, session: AsyncSession, row: LLCAgentBudget, before: dict, actor_user_id: Optional[str]
    ) -> None:
        """``budget.limit_updated`` for ``PATCH /limit``; ``before`` is :func:`limit_snapshot` taken pre-update."""
        await self._audit_budget(session, row, ActivityEventType.BUDGET_LIMIT_UPDATED, actor_user_id, before)

    async def ingest_cost_event(
        self,
        session: AsyncSession,
        agent_id: str,
        company_id: str,
        tokens_in: int,
        tokens_out: int,
        model: str,
        work_item_id: Optional[str] = None,
        bill_dollars: bool = True,
        idempotency_key: Optional[str] = None,
    ) -> Decimal:
        """Record token cost and enforce limits; see ``_charge_cost_event`` for the charge itself (GH#8215).

        ``idempotency_key`` (#21332): a repeat with the same key for the same agent charges once and
        returns the first result (``budget_idempotency`` has the policies). With a key the charge is
        committed here before the result is recorded; ``IngestInFlight`` is raised for a concurrent repeat.
        """
        args = (session, agent_id, company_id, tokens_in, tokens_out, model, work_item_id, bill_dollars)
        if not idempotency_key:
            return await self._charge_cost_event(*args)
        return await charge_once(
            session, agent_id, company_id, idempotency_key, lambda: self._charge_once_in_db(*args, idempotency_key)
        )

    async def _charge_once_in_db(self, *args: Any) -> Decimal:
        """Charge, or -- when the unique (company, agent, key) row already exists -- return the first cost (#21972).

        A replay is answered from the stored row BEFORE pricing or work-item checks run, so a repeat of a charge
        that already happened never fails on a cold price cache; the unique row still decides a concurrent first.
        """
        *charge_args, key = args
        session, agent_id, company_id = charge_args[:3]
        stored = await _stored_cost(session, agent_id, company_id, key)
        if stored is not None:
            return stored
        try:
            return await self._charge_cost_event(*charge_args, idempotency_key=key)
        except CostEventAlreadyRecorded:
            winner = await _stored_cost(session, agent_id, company_id, key)  # the conflict means it committed
            if winner is None:
                raise
            return winner

    async def _charge_cost_event(
        self,
        session: AsyncSession,
        agent_id: str,
        company_id: str,
        tokens_in: int,
        tokens_out: int,
        model: str,
        work_item_id: Optional[str] = None,
        bill_dollars: bool = True,
        idempotency_key: Optional[str] = None,
    ) -> Decimal:
        """Record token cost for an agent and enforce budget limits (GH#8215, GH#8997).

        ``bill_dollars=False`` is a run on a subscription login (#20266): it spent tokens, not
        dollars. Its event row and ``tokens_spent`` are recorded, but the event's cost is 0, so
        ``budget_spent`` is untouched and no dollar limit can be crossed; a token limit still holds.

        Also writes one ``company_os_cost_events`` row (#16016), tied to ``work_item_id``
        when given. Raises ``WorkItemNotInCompany`` if that item is not in ``company_id``.

        Supports two budget modes:
        - DOLLARS: tracks cost in USD, enforces budget_limit
        - TOKENS: tracks token counts, enforces token_limit

        Both modes track tokens_spent for analytics; only TOKENS mode enforces on tokens.

        Uses atomic UPDATE to avoid read-modify-write races across 4 uvicorn workers.

        Returns the dollar cost added this call (always calculated for analytics).
        Raises BudgetExhausted if spending exceeds the active budget mode limit;
        the recorded event and counter update are committed first, so a caller
        that rolls back on the exception does not lose spend that really happened
        (#20202). Raises UnpricedModel if the model is neither local nor in the live catalogue.
        """
        cost = await _cost_when_priced(model, agent_id, tokens_in, tokens_out) if bill_dollars else Decimal("0")

        total_tokens = tokens_in + tokens_out
        await _record_event(
            session, agent_id, company_id, work_item_id, (model, tokens_in, tokens_out, cost), idempotency_key
        )

        # Atomic increment — prevents lost-update across concurrent workers
        # Always update both dollar and token counters for analytics (GH#8997)
        await session.execute(
            text(
                "UPDATE llc_agent_budgets"
                " SET budget_spent = budget_spent + :cost,"
                "     tokens_spent = tokens_spent + :tokens"
                " WHERE agent_id = :agent_id AND company_id = :company_id"
            ),
            {
                "cost": str(cost),
                "tokens": total_tokens,
                "agent_id": agent_id,
                "company_id": company_id,
            },
        )

        # `populate_existing`: this read is what enforcement is decided on, so it
        # must reflect the UPDATE just issued rather than the caller's session
        # state. Without it SQLAlchemy's identity map returns the object the
        # caller already loaded, carrying its pre-UPDATE `budget_spent` -- a
        # plain SELECT does not overwrite already-loaded attributes.
        #
        # Not hypothetical, and not symmetrical between the two callers.
        # `POST /agent/cost-events` opens its own session and never pre-loads the
        # row, so its first read was fresh and the hard stop worked.
        # `POST /budgets/{agent_id}/ingest` calls `load_authorized` first -- which
        # puts the row in the identity map by design, that being the IDOR guard --
        # and then hands the SAME session here. Enforcement compared the
        # PRE-UPDATE spend against the limit, so `BudgetExhausted` could not fire
        # on that route at all. The hard stop #15859 exists for was inoperative on
        # one of its two callers, and nothing looked wrong: both routes returned a
        # correct cost, and only the enforcement that follows was reading a stale
        # number.
        #
        # Fixed in the service, not in the route: a service whose correctness
        # depends on whether its caller happened to load a row first breaks again
        # the next time someone adds a caller. There are four.
        result = await session.execute(_for_agent(agent_id, company_id).execution_options(populate_existing=True))
        row = result.scalar_one_or_none()

        if row is None:
            logger.warning(
                "No budget row for agent %s after ingest — skipping enforcement",
                agent_id,
            )
            return cost

        spent = Decimal(str(row.budget_spent))
        limit = Decimal(str(row.budget_limit))
        threshold = Decimal(str(row.alert_threshold))
        tokens_spent = int(row.tokens_spent)
        token_limit = int(row.token_limit) if row.token_limit is not None else None
        budget_mode = str(row.budget_mode)

        # Push updated state into cross-worker cache (GH#6630, GH#8997).
        await _tracker.record_state(
            AgentBudgetState(
                agent_id=agent_id,
                company_id=company_id,
                budget_mode=budget_mode,
                budget_spent=float(spent),
                budget_limit=float(limit),
                tokens_spent=tokens_spent,
                token_limit=token_limit,
                alert_threshold=float(threshold),
            )
        )

        # Enforce budget based on mode (GH#8997)
        if budget_mode == "tokens" and token_limit is not None:
            if token_limit_blocks(tokens_spent, token_limit):
                await _persist_then_stop(
                    session, BudgetExhausted(agent_id=agent_id, spent=tokens_spent, limit=token_limit)
                )
            if token_limit > 0 and tokens_spent / token_limit >= threshold:
                await self._emit_alert(agent_id, tokens_spent, token_limit)
        elif bill_dollars:
            # Default DOLLARS mode
            if spent > limit:
                await _persist_then_stop(
                    session, BudgetExhausted(agent_id=agent_id, spent=float(spent), limit=float(limit))
                )
            if limit > Decimal("0") and spent / limit >= threshold:
                await self._emit_alert(agent_id, float(spent), float(limit))

        return cost

    async def check_budget(
        self, session: AsyncSession, agent_id: str, company_id: str, row: Optional[LLCAgentBudget] = None
    ) -> Tuple[Decimal, bool, bool]:
        """Return (remaining, is_over_limit, alert_triggered) for an agent (GH#6630, GH#8997).

        remaining can be negative when spent exceeds limit.

        For TOKENS mode, remaining is in token count.
        For DOLLARS mode, remaining is in USD.

        Reads from SharedRuntimeBag cache first (GH#6630); falls back to DB
        on cache miss so correctness is preserved. A caller that already holds
        the agent's *row* passes it, and a miss then sends no query.
        """
        cached = await _tracker.get_state(company_id, agent_id)
        if cached is not None:
            return cached.remaining, cached.is_over_limit, cached.alert_triggered

        if row is None:
            row = (await session.execute(_for_agent(agent_id, company_id))).scalar_one_or_none()

        if row is None:
            return Decimal("0"), False, False

        budget_mode = str(row.budget_mode)
        spent = Decimal(str(row.budget_spent))
        limit = Decimal(str(row.budget_limit))
        tokens_spent = int(row.tokens_spent)
        token_limit = int(row.token_limit) if row.token_limit is not None else None
        threshold = Decimal(str(row.alert_threshold))

        # Calculate based on budget mode (GH#8997)
        if budget_mode == "tokens" and token_limit is not None:
            remaining = Decimal(str(token_limit - tokens_spent))
            is_over_limit = token_limit_blocks(tokens_spent, token_limit)
            alert_triggered = token_limit > 0 and tokens_spent / token_limit >= threshold
        else:
            remaining = limit - spent
            is_over_limit = spent > limit
            alert_triggered = limit > Decimal("0") and spent / limit >= threshold

        return remaining, is_over_limit, alert_triggered

    async def _emit_alert(self, agent_id: str, spent: float, limit: float) -> None:
        """Publish llc:budget_alert to Redis.

        Swallows all exceptions — Redis failure must NOT roll back the budget
        ingest transaction.
        """
        redis = await get_async_redis_client()
        if redis is None:
            logger.warning("Redis unavailable — skipping llc:budget_alert for %s", agent_id)
            return
        try:
            await redis.publish(
                "llc:budget_alert",
                json.dumps(
                    {
                        "agent_id": agent_id,
                        "spent": spent,
                        "limit": limit,
                    }
                ),
            )
        except Exception:
            logger.exception("Failed to emit llc:budget_alert for %s", agent_id)
