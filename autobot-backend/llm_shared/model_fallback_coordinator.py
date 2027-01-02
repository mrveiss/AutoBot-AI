# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Model-level fallback coordinator — wire fallback_chain + rate_limit_backoff
into actual call flow. (GH#8998)

When a provider returns a 429/quota error and backoff retries are exhausted,
this coordinator tries the next model in the configured fallback chain before
surfacing the error to the caller.

Architecture:
  Caller → execute_with_fallback() → provider.chat_completion()
                                       ↓ RateLimitError after backoff
                                    get_fallback_chain_manager().get_next_fallback()
                                       ↓ (model, provider) pair
                                    switch request to fallback model → retry

Audit trail: populated into LLMResponse.provider_metadata and logged at INFO
so ops dashboards can detect quota pressure before users notice.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton

from .failover_policy import hold_seconds, hop_can_be_sent, locality_allows, marks_provider_wide, may_fail_over
from .fallback_chain import FallbackHop, get_fallback_chain_manager
from .fallback_events import emit_fallback_event
from .headroom_routing import exhausted_window
from .models import LLMRequest, LLMResponse
from .optimization.rate_limiter import RateLimitError
from .provider_auth import ProviderAuthError
from .provider_degradation import AllCredentialsNeedReauthError, get_degradation_store
from .provider_egress import switch_refusal
from .provider_error_category import (
    ProviderErrorCategory,
    ProviderFailure,
    classify_provider_error,
    failure_from_exception,
    failure_from_response,
)
from .token_budget import _estimate_request_tokens

if TYPE_CHECKING:
    from .provider_registry import ProviderRegistry

logger = get_logger(__name__)

_MAX_FALLBACK_ATTEMPTS: int = env_int("AUTOBOT_MAX_FALLBACK_ATTEMPTS", 3)

REASON_RATE_LIMIT = "rate_limit_429"
#: Pre-emptive switch on observed headroom (#15028) -- no 429 was paid for.
REASON_HEADROOM_PREEMPT = "headroom_preempt"
#: Every remaining hop was skipped because the request cannot fit its context window (#21864).
REASON_REQUEST_TOO_LARGE = "request_exceeds_window"
#: The caller's own credential failed, so no fallback was attempted -- not an exhaustion (#22265).
REASON_CALLER_CREDENTIAL = "caller_credential_not_failed_over"


def _reason_for(category: ProviderErrorCategory) -> str:
    """The audit/event reason of a hop: the historic 429 string for a throttle, else the category."""
    return REASON_RATE_LIMIT if category is ProviderErrorCategory.RATE_LIMIT else category.value


class _ProviderFailureError(Exception):
    """Internal: a provider answered with a failover-eligible error response (#19753)."""

    def __init__(self, failure: ProviderFailure, response: LLMResponse) -> None:
        super().__init__(failure.message)
        self.failure = failure
        self.response = response


class _FallbackTrail:
    """Why each fallback hop of one request happened -- the audit trail (#15028)."""

    def __init__(self) -> None:
        self.reasons: list[str] = []
        self.preempted: list[dict] = []
        self.size_skipped: list[dict] = []
        self.skips_before_dispatch = 0  # len(size_skipped) when the request last moved onto a model

    @property
    def reason(self) -> str:
        """The reason of the most recent hop, or of the failure that ended the chain (429 before any failure)."""
        return self.reasons[-1] if self.reasons else REASON_RATE_LIMIT

    @property
    def ended_on_size_skip(self) -> bool:
        """True when a hop was size-skipped after the last model the request was moved onto (#21864)."""
        return len(self.size_skipped) > self.skips_before_dispatch

    def note_preempt(self, hop: "_PreemptiveSwitch", from_model: str) -> None:
        logger.info(
            "headroom-preempt: %r window %r near-exhausted -- switching %r -> %r before dispatch",
            hop.provider,
            hop.window,
            from_model,
            hop.next_model,
        )
        self.reasons.append(REASON_HEADROOM_PREEMPT)
        self.preempted.append(
            {"from_model": from_model, "from_provider": hop.provider, "window": hop.window,
             "to_model": hop.next_model, "to_provider": hop.next_provider}
        )  # fmt: skip


def _window_overflow(request: LLMRequest, model: str) -> dict | None:
    """The overflow record (model, estimated_tokens, window, reason) when *request* cannot fit *model*, else ``None``.

    The window is ``known_context_window_tokens`` and the estimate is the token budget's own request
    estimator (input + ``max_tokens``). An unknown window (0) is no evidence of overflow: the hop is offered (#21864).
    """
    from context_window_lookup import known_context_window_tokens

    window = known_context_window_tokens(model)
    estimated = _estimate_request_tokens(request)
    if window > 0 and estimated > window:
        return {"model": model, "estimated_tokens": estimated, "window": window, "reason": REASON_REQUEST_TOO_LARGE}
    return None


class _FallbackRun:
    """Mutable state of one ``execute_with_fallback`` call: where it started, where it is now, how it got there."""

    def __init__(self, request: LLMRequest) -> None:
        self.request = request
        self.primary_model = request.model_name or ""
        self.primary_provider = request.provider.value if request.provider else None
        self.model = self.primary_model
        self.provider = self.primary_provider
        self.chain_tried: list[str] = [self.model] if self.model else []
        self.operator_configured = (
            False  # whether the chain that moved us to ``self.model`` was written by the operator
        )
        self.last_error: LLMResponse | None = None
        self.trail = _FallbackTrail()

    @classmethod
    def after_failure(cls, request: LLMRequest, failure: ProviderFailure) -> "_FallbackRun":
        """A run for a call the caller already made and that failed with *failure* (#19753)."""
        run = cls(request)
        run.last_error = LLMResponse(content="", model=run.model, provider=run.provider or "", error=failure.message)
        return run

    def switch_to(self, model: str, provider: Optional[str], operator_configured: bool = False) -> None:
        """Move the request onto the next model of the chain."""
        self.model, self.provider, self.operator_configured = model, provider, operator_configured
        self.trail.skips_before_dispatch = len(self.trail.size_skipped)
        self.chain_tried.append(model)
        self.request = ModelFallbackCoordinator._clone_with_model(self.request, model, provider)

    def audit(self, attempt_count: int, *, fallback_used: bool, exhausted: bool = False) -> dict:
        """Keyword arguments for ``ModelFallbackCoordinator._annotate``."""
        return {
            "fallback_used": fallback_used,
            "primary_model": self.primary_model,
            "current_model": self.model,
            "attempt_count": attempt_count,
            "chain_tried": self.chain_tried,
            "exhausted": exhausted,
            "degraded_skipped": self.request.metadata.get("degraded_skipped"),
            "reason": self.trail.reason,
            "extra": self._hop_extra(fallback_used),
        }

    def _hop_extra(self, fallback_used: bool) -> dict:
        """Hop facts for the response: pre-emptive switches (#15028), destination provider, chain author (#19753)."""
        hop = {"fallback_provider": self.provider, "operator_configured": self.operator_configured}
        return {
            **({"preemptive_switches": list(self.trail.preempted)} if self.trail.preempted else {}),
            **({"size_skipped": list(self.trail.size_skipped)} if self.trail.size_skipped else {}),
            **(hop if fallback_used else {"fallback_provider": None, "operator_configured": None}),
        }


class _PreemptiveSwitch(Exception):
    """Internal: the selected provider is near-exhausted and a fallback has room (#15028)."""

    def __init__(
        self,
        provider: str,
        window: str,
        next_model: str,
        next_provider: Optional[str],
        operator_configured: bool = False,
    ) -> None:
        super().__init__(f"{provider} window {window!r} near-exhausted")
        self.operator_configured = operator_configured
        self.provider = provider
        self.window = window
        self.next_model = next_model
        self.next_provider = next_provider


class ModelFallbackCoordinator:
    """
    Coordinates model-level fallback on quota/rate limit exhaustion.

    Usage::

        coordinator = get_fallback_coordinator()
        response = await coordinator.execute_with_fallback(request, registry)

    The coordinator is stateless — the same singleton is safe for concurrent
    requests across all uvicorn workers.
    """

    async def execute_with_fallback(
        self,
        request: LLMRequest,
        registry: "ProviderRegistry",
        *,
        max_attempts: int = _MAX_FALLBACK_ATTEMPTS,
    ) -> LLMResponse:
        """
        Execute *request* with automatic model fallback on rate limit.

        Tries the primary model first. On RateLimitError, queries the fallback
        chain manager for the next model and retries, up to *max_attempts*
        total fallback hops. Returns the first successful response or the last
        error response when all fallbacks are exhausted.

        The returned LLMResponse.provider_metadata is extended with::

            {
                "fallback_used": True | False,
                "primary_model": "<primary model id>",
                "fallback_model": "<fallback model id>",   # only when fallback triggered
                "fallback_reason": "rate_limit_429",
                "attempt_count": 2,
                "fallback_chain_tried": ["<primary model id>", "<fallback model id>"],
            }
        """
        if not request.fallback_enabled:
            return await self._dispatch(request, registry)
        return await self._run_loop(_FallbackRun(request), registry, max_attempts, first_attempt=0)

    async def fail_over(
        self,
        request: LLMRequest,
        registry: "ProviderRegistry",
        failure: ProviderFailure,
        *,
        acted: bool,
        held: bool = False,
        max_attempts: int = _MAX_FALLBACK_ATTEMPTS,
    ) -> LLMResponse | None:
        """Continue *request* on the next model after a caller's own dispatch of it failed (#19753).

        For a caller that already made the first call itself -- the streaming chat path, which posts
        to the provider directly. ``None`` means "do not fail over, surface the original error":
        the turn already ``acted`` (emitted text or ran a tool, so a retry could replay a side
        effect), the failure is not failover-eligible, or no permitted model is left. Otherwise
        the request runs on the chain exactly as :meth:`execute_with_fallback` runs it, so the
        once-per-model rule, the skip window / quota hold and the locality rule are the same.
        ``held`` says the model was already held out when the call was skipped, so it is not
        marked again -- re-marking on every message would stretch a skip window without end.
        """
        if acted or not failure.category.failover_eligible or max_attempts < 1:
            logger.info("failover: not attempted (acted=%s category=%s)", acted, failure.category.value)
            return None
        run = _FallbackRun.after_failure(request, failure)
        if not may_fail_over(failure):  # a caller's own credential: audited, not failed over (#22265)
            await self._audit_not_failed_over(run)
            return None
        if not await self._on_failure(run, failure, 0, max_attempts, mark=not held):
            await self._emit(run, exhausted=True)  # every other exhaustion is audited, as _run_loop does
            return None
        return await self._run_loop(run, registry, max_attempts, first_attempt=1)

    async def _run_loop(
        self, run: "_FallbackRun", registry: "ProviderRegistry", max_attempts: int, *, first_attempt: int
    ) -> LLMResponse:
        """Dispatch ``run.request``, hopping down the chain on a failover-eligible failure."""
        for attempt in range(first_attempt, max_attempts + 1):
            try:
                # Last attempt never hops: an all-exhausted chain can't cycle (#15028).
                guard = self._headroom_guard(run.model, run.chain_tried) if attempt < max_attempts else None
                response = await self._dispatch(run.request, registry, hop_guard=guard, raise_failures=True)
                await self._finish_success(run, response, attempt)
                return response
            except _PreemptiveSwitch as hop:
                run.trail.note_preempt(hop, run.model)
                run.switch_to(hop.next_model, hop.next_provider, hop.operator_configured)
            except (RateLimitError, _ProviderFailureError, ProviderAuthError) as exc:
                failure = self._record_failure(run, exc)
                if not may_fail_over(failure):
                    await self._audit_not_failed_over(run)
                    return run.last_error
                if not await self._on_failure(run, failure, attempt, max_attempts):
                    break

        # All fallbacks exhausted.
        assert run.last_error is not None
        self._annotate(run.last_error, **run.audit(len(run.chain_tried), fallback_used=True, exhausted=True))
        await self._emit(run, exhausted=True)
        return run.last_error

    async def _audit_not_failed_over(self, run: "_FallbackRun") -> None:
        """The one audit of a failure on the caller's own credential, shared by both entry points (#22265).

        No fallback was attempted, so it is neither ``fallback_used`` nor ``exhausted``: the event names
        ``REASON_CALLER_CREDENTIAL`` and the response metadata records why the chain was not walked.
        """
        run.trail.reasons.append(REASON_CALLER_CREDENTIAL)
        logger.info("failover: not attempted for model=%r (%s)", run.model, REASON_CALLER_CREDENTIAL)
        audit = run.audit(len(run.chain_tried), fallback_used=False)
        audit["extra"] = {**audit["extra"], "not_failed_over_reason": REASON_CALLER_CREDENTIAL}
        assert run.last_error is not None
        self._annotate(run.last_error, **audit)
        await self._emit(run, fallback_model=None, fallback_provider=None)  # no destination: nothing was switched to

    @staticmethod
    def _record_failure(run: "_FallbackRun", exc: Exception) -> ProviderFailure:
        """Keep the failed attempt's response as the run's last error; return its classified failure."""
        if isinstance(exc, _ProviderFailureError):
            run.last_error = exc.response
            return exc.failure
        run.last_error = LLMResponse(content="", model=run.model, provider=run.provider or "", error=str(exc))
        if isinstance(exc, RateLimitError):
            return ModelFallbackCoordinator._rate_limit_failure(exc)
        return failure_from_exception(exc)

    @staticmethod
    def _rate_limit_failure(exc: RateLimitError) -> ProviderFailure:
        """A backoff-exhausted 429 is a throttle, or a plan limit when its text says so."""
        failure = classify_provider_error(str(exc), getattr(exc, "retry_after", None))
        if failure.category is ProviderErrorCategory.BILLING:
            return failure
        return ProviderFailure(ProviderErrorCategory.RATE_LIMIT, failure.message, failure.retry_after)

    async def _finish_success(self, run: "_FallbackRun", response: LLMResponse, attempt: int) -> None:
        """Annotate the audit metadata of a successful response and announce any fallback."""
        fallback_used = attempt > 0
        self._annotate(response, **run.audit(attempt + 1, fallback_used=fallback_used))
        if not fallback_used:
            return
        logger.info(
            "quota-fallback: request succeeded on attempt %d using model=%r provider=%r (primary=%r) chain=%s "
            "operator_configured=%s",
            attempt + 1,
            run.model,
            run.provider,
            run.primary_model,
            run.chain_tried,
            run.operator_configured,
        )
        await self._emit(run)

    async def _on_failure(
        self, run: "_FallbackRun", failure: ProviderFailure, attempt: int, max_attempts: int, *, mark: bool = True
    ) -> bool:
        """Hold the failed model out where that is fair to everyone, then pick the next usable one.

        Returns True when the loop should retry on the fallback, False when the chain is exhausted. The
        caller has already checked ``may_fail_over``. An exhaustion names the failure that ended the chain.
        """
        if mark:
            await self._mark_failed(run, failure)
        if attempt >= max_attempts:
            logger.warning(
                "quota-fallback: all %d fallback attempts exhausted for model=%r", max_attempts, run.primary_model
            )
            run.trail.reasons.append(_reason_for(failure.category))
            return False
        hop = await self._next_usable_hop(run)
        if hop is None:
            logger.warning("quota-fallback: no usable fallback for model=%r provider=%r", run.model, run.provider)
            run.trail.reasons.append(_reason_for(failure.category))
            if run.trail.ended_on_size_skip:  # the chain ended because its remaining hops could not hold the request
                run.trail.reasons.append(REASON_REQUEST_TOO_LARGE)
            return False
        self._log_hop(run, failure, attempt, hop)
        run.trail.reasons.append(_reason_for(failure.category))
        run.switch_to(hop.model, hop.provider, hop.operator_configured)
        return True

    @staticmethod
    def _log_hop(run: "_FallbackRun", failure: ProviderFailure, attempt: int, hop: FallbackHop) -> None:
        """One log line per hop, naming the destination provider and whether the operator wrote the chain."""
        logger.warning(
            "failover: model=%r failed (%s, attempt %d) -> model=%r provider=%r operator_configured=%s",
            run.model,
            failure.category.value,
            attempt + 1,
            hop.model,
            hop.provider,
            hop.operator_configured,
        )

    @staticmethod
    async def _mark_failed(run: "_FallbackRun", failure: ProviderFailure) -> None:
        """Mark the failed provider:model degraded for sibling workers (Issue #11519), if the provider is at fault.

        The mark is shared by every user and worker, so ``marks_provider_wide`` decides whether this
        failure may set it. A transient failure is skipped for the degradation window; a plan/quota
        limit is held until the provider's reset (#19753). Uses the provider the registry actually
        resolved at dispatch time -- the request may carry none.
        """
        failed_provider = run.request.metadata.get("selected_provider") or run.provider
        if not failed_provider:
            logger.debug("degradation: provider unresolved for model=%r — mark skipped", run.model)
            return
        if not marks_provider_wide(failure, failed_provider):
            logger.info(
                "degradation: %s failure of %s:%s is not provider-wide -- not marked",
                failure.category.value,
                failed_provider,
                run.model,
            )
            return
        ttl = hold_seconds(failure)
        extra = {"ttl_seconds": ttl} if ttl else {}
        await get_degradation_store().mark_degraded(failed_provider, run.model or None, **extra)

    @staticmethod
    async def _next_usable_hop(run: "_FallbackRun") -> FallbackHop | None:
        """The next chain hop that is untried, not held out, and allowed to receive this prompt.

        Each model is tried at most once per request (``chain_tried``). A hop that would move the
        prompt from a local provider to an external one is skipped unless the operator wrote the chain.
        A hop whose known context window cannot hold the request is skipped too (#21864); that is no
        degradation mark -- the model is healthy, this request is too big for it -- and is recorded on the trail.
        """
        manager, store = get_fallback_chain_manager(), get_degradation_store()
        tried = {m.lower() for m in run.chain_tried}
        from_provider = run.request.metadata.get("selected_provider") or run.provider
        model, owner = run.model, run.provider
        while (hop := manager.get_next_hop(model, owner)) is not None and hop.model.lower() not in tried:
            tried.add(hop.model.lower())
            allowed = hop_can_be_sent(hop.model, hop.provider) and locality_allows(
                from_provider, hop.provider, operator_configured=hop.operator_configured
            )
            if allowed and not (hop.provider and await store.is_degraded(hop.provider, hop.model)):
                if (overflow := _window_overflow(run.request, hop.model)) is None:
                    return hop
                logger.warning(
                    "failover: skipping %(model)r: request ~%(estimated_tokens)d tokens exceeds its window %(window)d",
                    overflow,
                )
                run.trail.size_skipped.append(overflow)
            model, owner = hop.model, hop.provider
        return None

    @staticmethod
    async def _emit(run: "_FallbackRun", *, exhausted: bool = False, **overrides: Any) -> None:
        """Publish the PROVIDER_FALLBACK event for *run* (reactive 429 or pre-emptive switch).

        ``overrides`` replace event fields, e.g. ``fallback_model=None`` when no model was switched to.
        """
        fields = {"fallback_model": run.model, "fallback_provider": run.provider, **overrides}
        await emit_fallback_event(
            conversation_id=run.request.metadata.get("conversation_id"),
            primary_model=run.primary_model,
            primary_provider=run.primary_provider,
            chain_tried=run.chain_tried,
            degraded_skipped=run.request.metadata.get("degraded_skipped"),
            exhausted=exhausted,
            reason=run.trail.reason,
            request_id=run.request.request_id,
            operator_configured=run.operator_configured,
            **fields,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    async def _dispatch(
        request: LLMRequest,
        registry: "ProviderRegistry",
        *,
        hop_guard: Optional[Callable[[str], Awaitable[None]]] = None,
        raise_failures: bool = False,
    ) -> LLMResponse:
        """Select provider for *request* and call chat_completion, raising on rate limit.

        *raise_failures* (#19753) also raises for a failover-eligible error response; off, it is returned as before.
        *hop_guard* (#15028) sees the resolved provider name before the call and
        may raise ``_PreemptiveSwitch``; ``None`` is exactly the reactive path.
        """
        provider_name: Optional[str] = request.provider.value if request.provider else None
        try:
            provider = await registry.get_provider_for_request(provider_name=provider_name, request=request)
        except AllCredentialsNeedReauthError as exc:
            # Not a rate limit: no fallback hop can help, and retrying is futile (#15022).
            return LLMResponse(content="", error=str(exc), model=request.model_name or "")
        if provider is None:
            refusal = await switch_refusal(registry, provider_name, model_name=request.model_name)
            reason = refusal or "All providers unavailable"
            return LLMResponse(content="", error=reason, model=request.model_name or "")
        if hop_guard is not None:
            await hop_guard(request.metadata.get("selected_provider") or provider.provider_name)
        # BaseProvider.chat_completion() raises RateLimitError when backoff exhausted.
        response = await provider.chat_completion(request)
        if raise_failures:
            ModelFallbackCoordinator._raise_if_failover_eligible(response)
        return response

    @staticmethod
    def _raise_if_failover_eligible(response: LLMResponse) -> None:
        """Raise ``_ProviderFailureError`` for an error response a different model could answer (#19753)."""
        failure = failure_from_response(response)
        if failure is not None and failure.category.failover_eligible:
            raise _ProviderFailureError(failure, response)

    @staticmethod
    def _headroom_guard(current_model: str, chain_tried: list[str]) -> Callable[[str], Awaitable[None]]:
        """Build the pre-dispatch check: switch only if observed headroom says so AND a fallback has room."""

        async def _guard(provider: str) -> None:
            entry = await exhausted_window(provider)
            if entry is None:
                return  # no (fresh) headroom data: today's reactive path, untouched
            manager = get_fallback_chain_manager()
            visited, model, owner = set(chain_tried), current_model, provider
            while (nxt := manager.get_next_hop(model, owner)) is not None and nxt.model not in visited:
                visited.add(nxt.model)
                permitted = hop_can_be_sent(nxt.model, nxt.provider) and locality_allows(
                    provider, nxt.provider, operator_configured=nxt.operator_configured
                )
                if permitted and (nxt.provider is None or await exhausted_window(nxt.provider) is None):
                    raise _PreemptiveSwitch(provider, entry.window, nxt.model, nxt.provider, nxt.operator_configured)
                model, owner = nxt.model, nxt.provider

        return _guard

    @staticmethod
    def _clone_with_model(
        request: LLMRequest,
        model: str,
        provider_name: Optional[str],
    ) -> LLMRequest:
        """Return a shallow copy of *request* with updated model/provider."""
        cloned = copy.copy(request)
        cloned.model_name = model
        if provider_name:
            from .models import ProviderType

            try:
                cloned.provider = ProviderType(provider_name.lower())
            except ValueError:
                cloned.provider = None
        else:
            cloned.provider = None
        return cloned

    @staticmethod
    def _annotate(
        response: LLMResponse,
        *,
        fallback_used: bool,
        primary_model: str,
        current_model: str,
        attempt_count: int,
        chain_tried: list[str],
        exhausted: bool = False,
        degraded_skipped: list[str] | None = None,
        reason: str = REASON_RATE_LIMIT,
        extra: dict | None = None,
    ) -> None:
        """Extend response.provider_metadata with fallback audit fields (+ the hop's *extra*, #15028, #19753)."""
        if response.provider_metadata is None:
            response.provider_metadata = {}
        response.fallback_used = fallback_used
        response.provider_metadata.update(
            {
                "fallback_used": fallback_used,
                "primary_model": primary_model,
                "fallback_model": current_model if fallback_used else None,
                "fallback_reason": reason if fallback_used else None,
                "attempt_count": attempt_count,
                "fallback_chain_tried": chain_tried,
                "fallback_exhausted": exhausted,
                "degraded_skipped": degraded_skipped or [],
                **(extra or {}),
            }
        )


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

get_fallback_coordinator = lazy_singleton(ModelFallbackCoordinator)


__all__ = ["ModelFallbackCoordinator", "get_fallback_coordinator"]
