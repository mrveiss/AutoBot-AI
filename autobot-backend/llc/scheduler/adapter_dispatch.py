# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Dispatch one heartbeat run to its agent's adapter, split out of ``heartbeat_scheduler.py`` (#21433).

The scheduler decides when a run starts and records how it ended. This module does the part between: choose the
adapter, give a registry adapter its run-scoped key, wait for the external run, and charge its usage.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Optional, Tuple

from autobot_shared.env_utils import env_float
from autobot_shared.logging_manager import get_logger
from user_management.database import get_async_session_factory

from ..adapters import AdapterRunStatus, AutoBotAgentAdapter, get_adapter
from ..config import AGENT_API_BASE_URL
from ..exceptions import BudgetExhausted, HeartbeatDispatchSkipped
from ..models.enums import LLCRunStatus
from ..org_role_authority import apply_org_role_bound, role_bound_enforced
from ..services.accessors import get_budget_service
from .auth_failure import adapter_run_failure, raise_for_scheduler_internal_status
from .dispatch_gate import adapter_block_reason
from .role_credentials import attach_role_credentials
from .run_key import ADAPTER_MAX_WAIT_SECONDS
from .run_key import issue_run_key as _issue_run_key
from .run_key import revoke_run_key as _revoke_run_key
from .usage_billing import agent_company_and_model, budget_session_scope, ingest_run_cost

logger = get_logger(__name__)

# Registry-adapter (e.g. claude_code) completion polling (GH#9622, GH#9623).
_ADAPTER_POLL_INTERVAL = env_float("LLC_ADAPTER_POLL_INTERVAL_SECONDS", 5.0)
_ADAPTER_MAX_WAIT_SECONDS = ADAPTER_MAX_WAIT_SECONDS


async def _dispatch_adapter(agent: Dict[str, Any], context: Dict[str, Any]) -> Optional[str]:
    """Route the heartbeat to the adapter configured for this agent.

    Returns the external_run_id produced by the adapter (for subprocess adapters),
    or None for in-process / skipped dispatches.

    ``autobot_agent`` agents run in-process via :class:`AutoBotAgentAdapter` (GH#8490). Every other ``adapter_type``
    comes from the adapter registry (GH#8226), e.g. ``claude_code`` runs as a CLI subprocess (GH#9622, GH#9623).
    """
    if role_bound_enforced():
        # #16950/#16974: bounded by its org role, or refused with the reason. Off by
        # default (owner decision #16974) until copilot_local/copilot_subscription can
        # actually enforce a bound -- see org_role_authority.py's module docstring.
        agent = apply_org_role_bound(agent)
    adapter_type = agent.get("adapter_type") or "autobot_agent"
    logger.debug("Dispatching adapter=%s agent=%s context_keys=%s", adapter_type, agent["agent_id"], sorted(context))

    if adapter_type == "autobot_agent":
        await _dispatch_autobot_agent(agent, context)
        return None

    # #20519: the same adapter check the agent lists show (GH#9951, GH#9793, GH#12478).
    reason = adapter_block_reason(adapter_type, agent.get("adapter_config"))
    if reason is not None:
        logger.warning("Heartbeat dispatch skipped for agent %s: %s", agent["agent_id"], reason)
        raise HeartbeatDispatchSkipped(agent["agent_id"], reason)
    adapter = get_adapter(adapter_type)

    return await _dispatch_registry_adapter(adapter, agent, context)


async def _dispatch_autobot_agent(agent: Dict[str, Any], context: Dict[str, Any]) -> None:
    """Dispatch an in-process AutoBot agent via :class:`AutoBotAgentAdapter`."""
    adapter_config = agent.get("adapter_config") or {}
    # No agent_class configured — degraded skip, not a phantom success (GH#9951).
    # The same decision the agent lists show (#20519).
    reason = adapter_block_reason("autobot_agent", adapter_config)
    if reason is not None:
        raise HeartbeatDispatchSkipped(agent["agent_id"], reason)

    # GH#8502: use run_blocking() so ProviderRateLimited propagates to _run_adapter
    # and triggers exponential-backoff recovery.  _run_adapter is already a
    # background task, so blocking here does not stall the poll loop.
    adapter = AutoBotAgentAdapter(agent_config=adapter_config, budget_session_factory=budget_session_scope)
    scoped = dict(context, agent_id=agent["agent_id"], company_id=str(agent.get("company_id") or ""))
    await adapter.run_blocking(scoped)


async def _context_with_run_key(agent: Dict[str, Any], context: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
    """Issue this run's LLC API key; returns its record (``None`` without one) and the context that carries it.

    The key is scoped to this agent (GH#9623). The adapter forwards it and the API base URL to the subprocess.
    """
    agent_id: str = agent["agent_id"]
    company_id = str(agent.get("company_id") or "")
    key_record = None
    enriched = dict(context, agent_id=agent_id, company_id=company_id, api_base=AGENT_API_BASE_URL)
    if company_id:
        key_record, raw_key = await _issue_run_key(agent_id, company_id)
        if raw_key:
            # Sensitive: plaintext run-scoped bearer token — never log this value.
            enriched["agent_api_key"] = raw_key
    else:
        logger.warning("agent %s has no company_id — dispatching without an LLC API key", agent_id)
    return key_record, enriched


async def _run_to_completion(
    adapter: Any, agent: Dict[str, Any], enriched: Dict[str, Any], key_record: Any
) -> Tuple[str, AdapterRunStatus]:
    """Start the external run and wait for its end; the run's key is revoked however this ends."""
    # GH#10217: include company_id so subscription adapters can resolve
    # company-scoped credential secrets (e.g. gh_token_secret) at invoke time.
    agent_id, company_id = agent["agent_id"], str(agent.get("company_id") or "")
    config = {"agent_id": agent_id, "company_id": company_id, "adapter_config": agent.get("adapter_config") or {}}
    external_run_id: Optional[str] = None
    try:
        # #20533; inside try so the run key is revoked on failure
        await attach_role_credentials(adapter, agent, enriched)
        external_run_id = await adapter.invoke(config, enriched)
        return external_run_id, await _await_adapter_completion(adapter, config, external_run_id)
    except asyncio.CancelledError:
        # Shutdown / task cancellation — kill the external run so it does not
        # outlive its about-to-be-revoked key, then propagate.
        if external_run_id is not None:
            await _safe_cancel(adapter, config, external_run_id)
        raise
    finally:
        if key_record is not None:
            await _revoke_run_key(agent_id, key_record.id, company_id or None)


async def _dispatch_registry_adapter(adapter: Any, agent: Dict[str, Any], context: Dict[str, Any]) -> Optional[str]:
    """Run a registry adapter to its end and charge its usage; returns the adapter's ``external_run_id``.

    Callers resolve the exact output file from that id (H1 fix — no mtime glob needed). A run that hit a provider
    rate limit raises ``ProviderRateLimited`` (GH#9773), so ``_run_adapter``'s backoff path (GH#8204) applies:
    the run is not recorded as FAILED, the checkout is kept, and the agent is re-queued.
    """
    key_record, enriched = await _context_with_run_key(agent, context)
    external_run_id, result = await _run_to_completion(adapter, agent, enriched, key_record)
    raise_for_scheduler_internal_status(agent, external_run_id, result)

    # GH#10220: forward parsed token usage to the agent's budget. BudgetExhausted
    # is re-raised (GH#8215 hard-stop → run marked FAILED); other cost errors are
    # best-effort and never fail an otherwise-successful run.
    await _ingest_adapter_usage(agent, result, external_run_id)

    # GH#9622: surface non-success terminal states so _run_adapter records the
    # run as FAILED (and the liveness monitor can act) instead of COMPLETED.
    if result.status != LLCRunStatus.COMPLETED:
        raise adapter_run_failure(agent, external_run_id, result)
    return external_run_id


async def _ingest_adapter_usage(agent: Dict[str, Any], result: AdapterRunStatus, run_id: Optional[str] = None) -> None:
    """Record a finished run's token usage (a failed run spent tokens too, #20202); ``run_id`` dedupes (#21332)."""
    if result.tokens_in is None and result.tokens_out is None:
        return  # adapter did not report usage (e.g. CLI without stream-json result)
    agent_id: str = agent["agent_id"]
    company, model = agent_company_and_model(agent)
    try:
        factory = get_async_session_factory()
        async with factory() as session:
            usage = (int(result.tokens_in or 0), int(result.tokens_out or 0))
            await ingest_run_cost(get_budget_service(), session, result, agent_id, company, usage, model, run_id)
            await session.commit()
    except BudgetExhausted:
        raise  # GH#8215 hard-stop — propagate so the run is recorded FAILED
    except Exception:
        logger.exception("Budget ingest failed for agent %s: this run's charge is lost (#20883)", agent_id)


async def _safe_cancel(adapter: Any, agent_config: Dict[str, Any], run_id: str) -> None:
    """Cancel an external run, swallowing adapter errors (best-effort)."""
    try:
        await adapter.cancel(agent_config, run_id)
    except Exception:
        logger.exception("Failed to cancel adapter run %s", run_id)


async def _await_adapter_completion(adapter: Any, agent_config: Dict[str, Any], run_id: str) -> AdapterRunStatus:
    """Poll ``adapter.status`` until the run is terminal or the max wait elapses.

    Returns the full terminal :class:`AdapterRunStatus` (carrying token usage for
    billing, GH#10220). Cancels the run if it overruns
    ``_ADAPTER_MAX_WAIT_SECONDS`` so the ephemeral key is never left live forever.
    """
    started = time.monotonic()
    while time.monotonic() - started < _ADAPTER_MAX_WAIT_SECONDS:
        result = await adapter.status(agent_config, run_id)
        if result.status.is_terminal():
            return result
        await asyncio.sleep(_ADAPTER_POLL_INTERVAL)

    logger.warning("Adapter run %s exceeded max wait — cancelling", run_id)
    await adapter.cancel(agent_config, run_id)
    return AdapterRunStatus(status=LLCRunStatus.TIMEOUT)
