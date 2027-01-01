# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Provider-normalised cost reporting endpoints (GH#8487).

Routes:
  GET /costs/by-agent-model   — lifetime token totals per agent, sourced from
                                llc_agent_budgets (GH#13067; see that route's
                                docstring — no per-model/provider breakdown
                                exists yet).
  GET /costs/quota-windows    — provider quota headroom per configured provider.

Token field normalisation
-------------------------
``_normalise_usage`` below maps each provider's raw usage-metadata field names
to the (input, cached, output) triple. It is kept for the per-model/provider
breakdown this module was originally specified to provide (GH#8215) once a
real per-event cost log exists; nothing calls it today (GH#13067).

  Provider   | input field           | cached field              | output field
  -----------|-----------------------|---------------------------|------------------
  Anthropic  | input_tokens          | cache_read_input_tokens   | output_tokens
  OpenAI     | prompt_tokens         | — (no public cache field) | completion_tokens
  Google     | prompt_token_count    | — (no public cache field) | candidates_token_count
  Mistral    | prompt_tokens         | — (no public cache field) | completion_tokens
  Groq       | prompt_tokens         | — (no public cache field) | completion_tokens

``cachedInputTokens`` is returned as 0 for providers that do not expose cache
hit counts (OpenAI, Google, Mistral, Groq).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.logging_manager import get_logger
from llc.api.operation_totals import (
    CurrencyAmountOut,
    OperationTotalsOut,
    ToolMonthlyOut,
    currency_amounts,
    operation_totals_out,
    tool_monthly_out,
)
from llc.deps import SESSION_DEP, assert_company_access
from llc.models.budget import LLCAgentBudget
from llc.services.model_tiers import get_model_tier_service
from llc.services.operation_cost import operation_totals
from llc.services.step_rollup import StepRollupService
from llm_shared.quota_headroom import QuotaHeadroomEntry, get_quota_headroom_store
from models.agent_org import AgentOrgNode
from user_management.services import TenantContext

logger = get_logger(__name__)

router = APIRouter(prefix="/costs", tags=["llc-costs"])

# ---------------------------------------------------------------------------
# Provider token field normalisation
# ---------------------------------------------------------------------------

# Maps provider key → (input_field, cached_field_or_None, output_field)
_PROVIDER_TOKEN_FIELDS: Dict[str, tuple[str, Optional[str], str]] = {
    "anthropic": ("input_tokens", "cache_read_input_tokens", "output_tokens"),
    "openai": ("prompt_tokens", None, "completion_tokens"),
    "google": ("prompt_token_count", None, "candidates_token_count"),
    "mistral": ("prompt_tokens", None, "completion_tokens"),
    "groq": ("prompt_tokens", None, "completion_tokens"),
    "together": ("prompt_tokens", None, "completion_tokens"),
}

# Quota window structures per provider
_PROVIDER_QUOTA_STRUCTURE: Dict[str, Dict[str, Any]] = {
    "anthropic": {
        "windows": ["5h_output_tokens", "7d_output_tokens"],
        "description": "5-hour and 7-day output token windows per model tier",
    },
    "openai": {
        "windows": ["rpm", "tpm", "daily_tokens"],
        "description": "Requests-per-minute, tokens-per-minute, and daily token limits",
    },
    "google": {
        "windows": ["rpm", "daily_requests"],
        "description": "Requests-per-minute and daily quota per model",
    },
    "mistral": {
        "windows": ["rpm", "monthly_tokens"],
        "description": "Requests-per-minute and monthly token budget",
    },
    "groq": {
        "windows": ["rpm", "tpm"],
        "description": "Requests-per-minute and tokens-per-minute",
    },
}


def _normalise_usage(usage: Dict[str, Any], provider: str) -> tuple[int, int, int]:
    """Return (input_tokens, cached_input_tokens, output_tokens) from raw usage dict.

    Uses provider-specific field names; falls back to 0 for unknown fields.
    """
    if not usage:
        return 0, 0, 0

    fields = _PROVIDER_TOKEN_FIELDS.get(provider, ("prompt_tokens", None, "completion_tokens"))
    input_field, cached_field, output_field = fields

    input_tokens = int(usage.get(input_field, 0) or 0)
    cached_tokens = int(usage.get(cached_field, 0) or 0) if cached_field else 0
    output_tokens = int(usage.get(output_field, 0) or 0)

    return input_tokens, cached_tokens, output_tokens


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------


class AgentModelCost(BaseModel):
    """Normalised token usage for one agent/model pair.

    ``input_tokens``/``cached_input_tokens``/``output_tokens`` require a
    real per-event log to populate honestly (GH#13067) — ``llc_agent_budgets``
    only accumulates a single combined ``tokens_spent`` counter
    (``llc/services/budget.py``'s ``total_tokens = tokens_in + tokens_out``),
    with no record of the input/output split. Rather than presenting that
    combined total under one of the three split fields — which would apply
    the wrong per-token pricing rate to whichever share it silently
    misrepresents — they stay ``0`` and the real number is reported only in
    ``total_tokens``, following ``llc/api/budget.py``'s ``list_cost_events``
    precedent for the identical gap.
    """

    agent_id: str
    agent_name: str
    provider: Optional[str]
    model: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    total_tokens: int
    window: str = "lifetime"


class QuotaHeadroomReading(BaseModel):
    """One observed headroom reading for a provider's rate-limit window.

    Sourced from ``QuotaHeadroomStore`` (#15026), which records what the
    provider itself reported (rate-limit response headers, a 429's
    ``retry-after``) — never a computed guess.
    """

    window: str
    limit: Optional[float] = None
    remaining: Optional[float] = None
    utilization: Optional[float] = None
    resets_at: Optional[float] = None
    observed_at: Optional[float] = None
    source: str = ""


class QuotaWindow(BaseModel):
    """Quota headroom for one provider."""

    provider: str
    windows: List[str]
    description: str
    # #16951: real observed readings, one per RECORDED entry — not filtered to
    # the static `windows` list above. `windows` documents the vocabulary a
    # provider's own dashboard uses (rpm/tpm/etc.); a real writer is not
    # bound to it, and the one writer this store actually has today
    # (rate_limit_backoff.py's 429 handler) records under "requests" instead
    # (see quota_headroom.py's docstring). Filtering headroom to `windows`
    # silently dropped exactly that data — the same defect class as a
    # fabricated zero, from the other side: real data that does not match an
    # expected shape must still be shown, not discarded.
    headroom: List[QuotaHeadroomReading] = Field(default_factory=list)
    note: str


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def _company_uuid(company_id: str):
    """The company as a bound UUID, for joining against a UUID column.

    `agent_org_nodes.company_id` is UUID while the budget row carries the company
    as text, and casting the UUID side to text does **not** bridge them: SQLite
    renders it as unhyphenated hex, which never equals `str(uuid)`. The outer
    join then matches nothing and every enriched name falls back to the slug --
    the same defect that made the watchdog's scoped pause a no-op (#15812).
    Binding a real `uuid.UUID` lets SQLAlchemy render it per dialect.

    Returns None when the value is not a UUID, so the caller can omit the
    predicate rather than join on something that cannot match.
    """
    try:
        return uuid.UUID(str(company_id))
    except (TypeError, ValueError):
        return None


@router.get("/by-agent-model", response_model=List[AgentModelCost])
async def costs_by_agent_model(
    company_id: Optional[str] = Query(None, description="Filter by company UUID"),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[AgentModelCost]:
    """Return lifetime token totals per agent for a company.

    Originally specified against ``llc_cost_events`` (GH#8215's per-event log
    with model/provider columns), a table that was never migrated — confirmed
    absent from every migration tree, so this endpoint always raised
    ``UndefinedTable`` and silently returned ``[]`` (GH#13067). The actual
    writer, ``BudgetService.ingest_cost_event``, only maintains a lifetime
    aggregate on ``llc_agent_budgets`` (no per-model dimension, no timestamp),
    so each row here is one lifetime token total per agent with
    ``model="unknown"`` rather than a real per-model/time-windowed breakdown.
    ``llc/services/agent_scorecard.py`` hit the identical gap and made the
    same sourcing choice for spend.
    """
    if company_id:
        assert_company_access(ctx, company_id)
    effective_company_id = company_id or str(ctx.org_id)
    if not effective_company_id:
        return []

    result = await session.execute(
        select(LLCAgentBudget, AgentOrgNode.name)
        .outerjoin(
            AgentOrgNode,
            and_(
                AgentOrgNode.agent_id == LLCAgentBudget.agent_id,
                AgentOrgNode.company_id == _company_uuid(effective_company_id),
            ),
        )
        .where(LLCAgentBudget.company_id == effective_company_id)
        .order_by(LLCAgentBudget.agent_id)
    )

    return [
        AgentModelCost(
            agent_id=budget.agent_id,
            agent_name=agent_name or budget.agent_id,
            provider=None,
            model="unknown",
            input_tokens=0,
            cached_input_tokens=0,
            output_tokens=0,
            total_tokens=int(budget.tokens_spent),
            window="lifetime",
        )
        for budget, agent_name in result.all()
    ]


def _build_quota_window(provider: str, entries: List[QuotaHeadroomEntry]) -> QuotaWindow:
    """Assemble one provider's response from its static structure and real entries.

    Every entry ``all_entries`` returned is shown — never filtered to the
    static ``windows`` vocabulary below, which documents what a provider's own
    dashboard calls its windows and is not a constraint on what a writer may
    record (#16951). ``windows`` and ``headroom`` can therefore name different
    window strings for the same provider; that is a true statement about two
    different things (the vocabulary a provider defines, and what has actually
    been observed), not a bug to reconcile.
    """
    structure = _PROVIDER_QUOTA_STRUCTURE.get(provider, {})
    headroom = [
        QuotaHeadroomReading(
            window=entry.window,
            limit=entry.limit,
            remaining=entry.remaining,
            utilization=entry.utilization,
            resets_at=entry.resets_at,
            observed_at=entry.observed_at,
            source=entry.source,
        )
        for entry in entries
    ]
    return QuotaWindow(
        provider=provider,
        windows=structure.get("windows", ["rpm"]),
        description=structure.get("description", f"Rate limit windows for provider {provider!r}"),
        headroom=headroom,
        note=(
            "Live headroom below, as last observed from the provider."
            if headroom
            else "No headroom observed yet for this provider — no call has recorded a rate-limit reading."
        ),
    )


@router.get("/quota-windows", response_model=List[QuotaWindow])
async def quota_windows(
    company_id: Optional[str] = Query(None, description="Filter by company UUID"),
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[QuotaWindow]:
    """Return provider quota window structures, with real observed headroom (#16951, #15026).

    Each entry describes the rate-limit windows applicable to the provider
    (e.g. RPM + TPM for OpenAI; 5-hour + 7-day output token windows for
    Anthropic), plus whatever ``QuotaHeadroomStore`` has actually observed for
    it — the provider's own rate-limit response headers and 429s, recorded by
    ``llm_shared/rate_limit_backoff.py`` on every LLM call. A window with no
    reading yet reports none rather than a fabricated zero: "never observed"
    and "confirmed empty" are different facts.
    """
    if company_id:
        assert_company_access(ctx, company_id)
    svc = get_model_tier_service()

    # "Actively used" providers were meant to come from llc_cost_events
    # (GH#8487), but that table was never migrated (GH#13067) and its real
    # replacement, llc_agent_budgets, carries no provider column — there is
    # currently no per-company usage signal to source this from, so the
    # response is the platform tier map only.
    tier_map = svc.get_tier_map()
    all_providers = set(tier_map.keys())
    store = get_quota_headroom_store()

    results: List[QuotaWindow] = []
    for p in sorted(all_providers):
        if p not in _PROVIDER_QUOTA_STRUCTURE and p not in tier_map:
            continue
        results.append(_build_quota_window(p, await store.all_entries(provider=p)))
    return results


# ---------------------------------------------------------------------------
# What the mapped operation costs to run (#14599)
# ---------------------------------------------------------------------------


class RollupBucketOut(BaseModel):
    """One grouping's monthly total, with the coverage behind it.

    ``per_month`` is the sum of the steps that could be costed, or ``None``
    when the bucket spans currencies (``per_currency`` then has the amounts).
    It is reported
    beside ``costed`` / ``not_costable`` rather than alone, because a partial
    total presented as a complete one is indistinguishable from a complete one
    by looking at it — the arithmetic form of the failure #14064, #13617 and
    #14556 each produced in this area.
    """

    key: str
    label: str
    #: ``None`` when ``is_mixed_currency`` — different currencies are never
    #: added together and no exchange rate is invented (#14670).
    per_month: Optional[Decimal]
    #: One entry per currency, always present; the figures to show when mixed.
    per_currency: List[CurrencyAmountOut]
    is_mixed_currency: bool
    costed: int
    not_costable: int
    total_steps: int
    is_complete: bool
    currencies: List[str]
    #: by_tool only: the tool's own monthly cost (#14847). ``per_month`` above stays labour.
    tool_cost: Optional[ToolMonthlyOut] = None


class StepRollupResponse(BaseModel):
    by_role: List[RollupBucketOut]
    by_tool: List[RollupBucketOut]
    #: What ``per_month`` of every bucket counts.
    bucket_basis: str = "labour"
    totals: OperationTotalsOut


def _bucket_out(bucket) -> RollupBucketOut:  # noqa: ANN001
    return RollupBucketOut(
        key=bucket.key,
        label=bucket.label,
        per_month=bucket.per_month,
        per_currency=currency_amounts(bucket.amounts),
        is_mixed_currency=bucket.is_mixed_currency,
        costed=bucket.costed,
        not_costable=bucket.not_costable,
        total_steps=bucket.total_steps,
        is_complete=bucket.is_complete,
        currencies=bucket.currencies,
    )


@router.get("/step-rollup", response_model=StepRollupResponse)
async def step_rollup(
    company_id: str = Query(..., description="Company UUID"),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> StepRollupResponse:
    """Monthly cost of the company's process steps, by role and by tool, and of the operation.

    ``totals`` says labour, tools and what is not recorded (#14847).
    A sum over what the canvas already shows, from the same ``derive_step_cost`` the per-step panel
    uses — so the two can never disagree. Read-only; composes existing rows and creates nothing.

    A step whose role carries several tools contributes its full cost to each
    of those tools, because "what does this tool cost us to operate" is the
    question being answered. The tool totals therefore do not sum to the role
    totals, by design.
    """
    assert_company_access(ctx, company_id)
    company = uuid.UUID(str(company_id))
    buckets = await StepRollupService().rollup(session, company)
    totals = await operation_totals(session, company, buckets["by_role"])
    own = {item.name: tool_monthly_out(item) for item in totals.items}
    by_tool = [_bucket_out(b) for b in buckets["by_tool"]]
    for bucket in by_tool:
        bucket.tool_cost = own.get(bucket.key)
    return StepRollupResponse(
        by_role=[_bucket_out(b) for b in buckets["by_role"]],
        by_tool=by_tool,
        totals=operation_totals_out(totals),
    )
