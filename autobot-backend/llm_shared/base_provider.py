# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Base provider abstraction for the multi-provider LLM layer (#1806).

All provider implementations in this package inherit from BaseProvider and
return the shared LLMResponse / use the shared LLMRequest dataclasses that
are already defined in llm_shared.models.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Dict, List, Optional

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitBreakerOpenError,
    get_circuit_breaker_manager,
)
from autobot_shared.coordination.run_progress import record_progress
from autobot_shared.endpoint_identity import endpoint_without_credentials
from autobot_shared.http_egress_guard import EgressBlockedError
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_hosted_models import hosted_default_model
from constants import CircuitBreakerDefaults

from .admission import ADMISSION_TIMEOUT_KEY, AdmissionGate, AdmissionTimeout
from .cross_worker_rate_limiter import get_llm_rate_limiter
from .models import LLMRequest, LLMResponse, LLMSettings
from .notify_delivery import AttemptState, deliver, deliver_terminal
from .observability import registry as obs_registry
from .provider_auth import ProviderAuthError, ProviderAuthStrategy, StaticApiKeyAuth, TokenExpiredError
from .provider_degradation import DegradationCause, get_degradation_store
from .provider_egress import assert_provider_egress_allowed, guard_stream, provider_base_url
from .quota_headroom import get_quota_headroom_store
from .rate_limit_backoff import extract_rate_limit_info, get_backoff_handler, raise_if_rate_limited
from .rate_limit_headers import has_header_mapping, parse_rate_limit_headers
from .structured_output import StructuredOutputMode, effective_mode, note_structured_output
from .token_budget import get_token_budget_gate

logger = get_logger(__name__)

# GH#11488: one breaker config for all provider completion breakers. ``timeout=None``
# is deliberate — the breaker owns availability accounting only; latency budgets
# belong to each provider/SDK (some use unbounded reads for long local generations,
# and ``LLMRequest.timeout`` may legitimately exceed any fixed constant here).
_LLM_BREAKER_CONFIG = CircuitBreakerConfig(
    failure_threshold=CircuitBreakerDefaults.LLM_FAILURE_THRESHOLD,
    recovery_timeout=CircuitBreakerDefaults.LLM_RECOVERY_TIMEOUT,
    timeout=None,
)


class _CompletionErrorSignal(Exception):
    """Internal: carries an error LLMResponse through the circuit breaker.

    ``_chat_completion_impl`` must not raise (errors travel via
    ``LLMResponse.error``), so the breaker cannot observe failures directly.
    Raising this inside the breaker-guarded call records the failure; the
    caller unwraps and returns the original response (#11488).
    """

    def __init__(self, response: LLMResponse) -> None:
        super().__init__(response.error or "provider completion failed")
        self.response = response


class BaseProvider(ABC):
    """
    Abstract base class for all LLM provider implementations.

    Concrete providers must implement:
      - _chat_completion_impl(request) -> LLMResponse
      - stream_completion(request) -> AsyncIterator[str]
      - is_available() -> bool
      - list_models() -> List[str]

    Provider name must be set as a class attribute on each subclass and
    must match a ProviderType enum value (lowercase).
    """

    #: Override in each subclass with the provider's string identifier.
    provider_name: str = ""

    #: #17305: what this provider does with ``LLMRequest.structured_output``.
    #: ``NONE`` is the honest default -- a provider that has not wired a
    #: native schema/JSON mode declares that rather than dropping the flag
    #: silently, which is what every hosted provider used to do.
    structured_output_mode: StructuredOutputMode = StructuredOutputMode.NONE

    #: #17305: True where the native mode REQUIRES a schema, so a request
    #: without one has nothing to map onto (Anthropic's output_config.format).
    structured_output_requires_schema: bool = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Put the privacy-switch gate (#19822) on every subclass's own ``stream_completion``."""
        super().__init_subclass__(**kwargs)
        if "stream_completion" in cls.__dict__:
            cls.stream_completion = guard_stream(cls.__dict__["stream_completion"])  # type: ignore[method-assign]

    def __init__(
        self,
        settings: Dict[str, Any] | None = None,
        auth_strategy: Optional[ProviderAuthStrategy] = None,
    ) -> None:
        """
        Initialize the provider.

        Args:
            settings: Optional dict of provider-specific configuration values.
                      Keys are provider-specific (e.g., ``api_key``,
                      ``base_url``, ``default_model``).
            auth_strategy: Optional auth strategy (``StaticApiKeyAuth``, ``OAuthAuth``,
                           ``DeviceCodeAuth``, ``SessionAuth``).  When omitted, the
                           legacy ``settings["api_key"]`` path is used via
                           ``StaticApiKeyAuth`` — fully backward-compatible.
        """
        self.settings: Dict[str, Any] = settings or {}
        self._total_requests = 0
        self._total_errors = 0
        # Resolve auth strategy: explicit arg wins; fall back to StaticApiKeyAuth when an
        # api_key is present in settings; leave None for local providers (Ollama etc.)
        # that need no credential at all.
        if auth_strategy is not None:
            self._auth_strategy: Optional[ProviderAuthStrategy] = auth_strategy
        elif self.settings.get("api_key"):
            self._auth_strategy = StaticApiKeyAuth(self.settings["api_key"])
        else:
            self._auth_strategy = None
        # GH#16527: per-provider in-flight concurrency cap. settings takes a
        # per-instance override; otherwise the default documented in config
        # (LLMSettings.max_concurrent_requests, env LLM_MAX_CONCURRENT) applies.
        # Distinct from get_llm_rate_limiter() below, which paces requests over
        # time rather than bounding how many are in flight at once. Covers
        # chat_completion() only — stream_completion() is implemented
        # independently per provider subclass with no shared wrapper to hook;
        # tracked as a stated gap in #16538, not silently dropped.
        max_concurrent = self.settings.get("max_concurrent_requests")
        if max_concurrent is None:
            max_concurrent = LLMSettings().max_concurrent_requests
        self._admission = AdmissionGate(max_concurrent)
        logger.debug("Initialized %s provider (auth=%s)", self.provider_name, type(self._auth_strategy).__name__)

    async def chat_completion(self, request: LLMRequest) -> LLMResponse:
        """
        Execute a chat completion and return a fully populated LLMResponse.

        Wraps ``_chat_completion_impl`` with:
        - Issue #8170: cross-worker Redis rate limiter (proactive token acquire)
        - GH#8502: exponential backoff + auto-resume on provider rate-limit / quota reset
        - GH#11488: per-provider circuit breaker (fail fast while a provider is down)
        - Observer fan-out (GH#6593)

        Errors are returned via ``LLMResponse.error`` so the registry can
        perform fallback — implementations must not raise.
        """
        provider_key = self.provider_name or "default"
        try:
            # #19822: before any SDK call, against the URL the provider will really call
            await assert_provider_egress_allowed(provider_key, self.settings, provider_base_url(self))
        except EgressBlockedError as exc:
            return self._breaker_error_response(request, str(exc), time.monotonic())
        # Issue #14211: the request may reach chat_completion without going
        # through ProviderRegistry.get_provider_for_request (which sets this
        # too) — e.g. direct provider usage in structured_ops/tests. Setting
        # it here guarantees notify_error (which only receives `request`, no
        # metadata) can always resolve the real provider.
        request.metadata["selected_provider"] = provider_key
        # #17305: record the structured-output mode this provider actually
        # applies (and warn when the flag is a no-op here) before the call,
        # so the capability is on the request whatever the outcome.
        note_structured_output(request, provider_key, self.applied_structured_output_mode(request))
        handler = get_backoff_handler()

        async def _attempt() -> LLMResponse:
            entered = time.monotonic()
            try:
                # #11498: if the completion breaker is OPEN and still cooling, fail
                # fast BEFORE taking a shared cross-worker rate-limit token so a down
                # provider doesn't burn tokens other workers could use. OPEN-but-
                # ready-to-probe is NOT rejecting, so it falls through and
                # _guarded_completion transitions the breaker to HALF_OPEN to recover.
                if self._completion_circuit_breaker().is_rejecting:
                    return self._breaker_error_response(request, f"{provider_key} circuit breaker open", entered)
                # Issue #14211: only reached once the breaker guarantees a matching
                # notify_response/notify_error below, so the recorder's in-flight
                # gauge stays balanced.
                attempt = AttemptState()
                if await deliver(self._notify_request_started(request, provider_key), attempt):
                    # Cancelled during the start delivery: the start needs its terminal, sequenced after it.
                    err = self._notify_error(asyncio.CancelledError(), request)
                    await deliver_terminal(attempt, err, cancelled=True)
                    raise asyncio.CancelledError
                return await self._complete_in_slot(request, provider_key, entered, attempt)
            finally:
                record_progress()  # every exit of every attempt is progress (#15950 AC4)

        try:
            return await handler.execute_with_retry(_attempt, provider=provider_key)
        except Exception:
            # Backoff exhausted — return the last error response if we have one,
            # otherwise let the exception propagate to the registry for fallback.
            raise

    async def _complete_in_slot(
        self, request: LLMRequest, provider_key: str, entered: float, attempt: AttemptState
    ) -> LLMResponse:
        """Wait for the concurrency slot and rate-limit token, then run the call (#21914).

        ``queue_wait_ms`` (attempt entry until slot and token are both held) and
        provider ``latency_ms`` are measured separately: the latency clock starts
        only once both are held, so a long queue never reads as a slow provider.
        The wait travels on the same observation as ``response.metadata["queue_wait_ms"]``.

        #14211: the request-started notify already fired, so every exit yields exactly one terminal
        event: notify_response on success, notify_error on a failure, a rate limit (#21929) or a
        cancellation while still queued. A cancellation after a terminal delivery has begun propagates
        without a second one (``attempt.terminal_started``, #23031).
        """
        try:
            # GH#16527: bound in-flight requests per provider before the rate-limit token.
            async with self._admission.slot(request.priority):
                # Issue #8170: cross-worker Redis token; allow-all when Redis is unavailable.
                async with get_llm_rate_limiter().acquire(provider_key):
                    return await self._timed_completion(request, entered, attempt)
        except AdmissionTimeout as exc:
            return await self._admission_timeout_response(request, exc, entered, attempt)
        except (Exception, asyncio.CancelledError) as exc:
            if not attempt.terminal_started:
                cancelled = isinstance(exc, asyncio.CancelledError)
                await deliver_terminal(attempt, self._notify_error(exc, request), cancelled=cancelled)
            raise

    async def _timed_completion(self, request: LLMRequest, entered: float, attempt: AttemptState) -> LLMResponse:
        """Run the provider call once slot and token are held; stamp latency and queue wait (#21914)."""
        start = time.monotonic()
        response = await self._guarded_completion(request)
        latency_ms = (time.monotonic() - start) * 1000
        response.metadata.setdefault("request_type", self._request_type_label(request))
        response.metadata["queue_wait_ms"] = (start - entered) * 1000
        # GH#8502: raise so the backoff handler can retry. Checked before notify_response so a
        # rate-limited attempt ends in ONE terminal event, the notify_error below (#21929).
        raise_if_rate_limited(response)
        await deliver_terminal(attempt, self._notify_response(response, latency_ms))
        return response

    async def _admission_timeout_response(
        self, request: LLMRequest, exc: AdmissionTimeout, entered: float, attempt: AttemptState
    ) -> LLMResponse:
        """Error response for a call that never got a slot (#21917).

        Returned, not raised, per the ``chat_completion`` contract. The call never reached the provider, so the
        breaker is untouched (admission precedes ``_guarded_completion``), it is not a provider error and the
        error counters are not bumped; ``failure_from_response`` reads the metadata marker and never fails over.
        """
        waited = time.monotonic() - entered
        response = LLMResponse(
            content="",
            model=request.model_name or "",
            provider=self.provider_name,
            processing_time=waited,
            request_id=request.request_id,
            error=f"admission timeout: {exc}",
            metadata={
                ADMISSION_TIMEOUT_KEY: True,
                "request_type": self._request_type_label(request),
                "queue_wait_ms": waited * 1000,  # the queue wait, kept out of provider latency (#21914)
            },
        )
        # the one terminal event; the provider never ran, so latency is 0
        await deliver_terminal(attempt, self._notify_response(response, 0.0))
        return response

    def applied_structured_output_mode(self, request: LLMRequest) -> StructuredOutputMode:
        """Return the structured-output mode this provider applies to *request* (#17305).

        The default derives it from the declared capability: a schema-capable
        provider falls back to bare JSON mode when the request carries no
        schema. A provider whose native mode *requires* a schema (Anthropic)
        overrides this -- reporting ``json_object`` there would claim a
        constraint the payload does not carry.
        """
        return effective_mode(
            request,
            self.structured_output_mode,
            requires_schema=self.structured_output_requires_schema,
        )

    @staticmethod
    def _request_type_label(request: LLMRequest) -> str:
        """Return ``request.llm_type`` as a plain Prometheus label value.

        Issue #14211: ``LLMType`` subclasses ``str`` for equality/dict-lookup
        interop (#11019), but ``Enum.__str__`` still wins over the ``str``
        mixin — ``str(LLMType.GENERAL) == "LLMType.GENERAL"``, not
        ``"general"``. ``.value`` (or the raw string, when a caller already
        passed one) is what a Prometheus label wants.
        """
        llm_type = request.llm_type
        return llm_type.value if hasattr(llm_type, "value") else str(llm_type)

    @staticmethod
    async def _notify_request_started(request: LLMRequest, provider_key: str) -> None:
        """Notify observers of the request, awaited inline (GH#6593, #14211, #23031).

        Observers are awaited, not spawned: the registry fan-out isolates each observer's
        exception (``return_exceptions``), so one bad observer cannot fail the request, and
        awaiting leaves no pending task behind. Request-before-terminal order is now guaranteed.
        """
        await obs_registry.notify_request(request, {"provider": provider_key})

    @staticmethod
    async def _notify_response(response: LLMResponse, latency_ms: float) -> None:
        """Notify observers of the terminal response, awaited inline (GH#6593, #23031)."""
        await obs_registry.notify_response(response, latency_ms, 0.0)

    @staticmethod
    async def _notify_error(exc: Exception, request: LLMRequest) -> None:
        """Notify observers of the terminal error, awaited inline (GH#6593, #23031)."""
        await obs_registry.notify_error(exc, request)

    def _completion_circuit_breaker(self) -> "CircuitBreaker":
        """Return this provider's completion circuit breaker (GH#11488).

        Name-keyed on ``{provider_name}_service`` so all instances of a
        provider share one breaker (config binds on first registration).
        """
        name = f"{self.provider_name or 'default'}_service"
        return get_circuit_breaker_manager().get_circuit_breaker(name, _LLM_BREAKER_CONFIG)

    def _breaker_error_response(self, request: LLMRequest, error: str, start: float) -> LLMResponse:
        """Build the error LLMResponse for breaker-open / breaker-timeout outcomes."""
        self._total_requests += 1  # blocked attempts still count as requests
        self._total_errors += 1
        return LLMResponse(
            content="",
            model=request.model_name or "",
            provider=self.provider_name,
            processing_time=time.monotonic() - start,
            request_id=request.request_id,
            error=error,
        )

    async def _guarded_completion(self, request: LLMRequest) -> LLMResponse:
        """Run ``_chat_completion_impl`` through the token budget gate and the
        provider circuit breaker (GH#11488, GH#11541).

        GH#11541: a pre-flight cumulative token budget check runs first —
        over-budget requests short-circuit with an error response and never
        reach the breaker, so the gate cannot affect breaker failure stats
        (the breaker contract is untouched).

        Error responses count as breaker failures — except rate limits, which
        the backoff handler owns (GH#8502) and which prove the provider is up.
        An open breaker fails fast with an error response, sparing the caller
        the provider's connect/latency cost while it is down. (The response
        surfaces like any provider error; registry-level avoidance of
        breaker-open providers is tracked separately.)
        """
        budget_block = await get_token_budget_gate().evaluate(request)
        if budget_block is not None:
            self._total_requests += 1
            self._total_errors += 1
            return budget_block

        breaker = self._completion_circuit_breaker()
        start = time.monotonic()

        async def _run() -> LLMResponse:
            response = await self._chat_completion_impl(request)
            is_rate_limited, _ = extract_rate_limit_info(response)
            if response.error and not is_rate_limited:
                raise _CompletionErrorSignal(response)
            return response

        try:
            response = await breaker.call_async(_run)
        except _CompletionErrorSignal as signal:
            response = signal.response
        except CircuitBreakerOpenError as exc:
            logger.warning("Provider %s circuit breaker open; failing fast", self.provider_name)
            return self._breaker_error_response(request, f"circuit breaker open: {exc}", start)
        except TimeoutError as exc:
            return self._breaker_error_response(request, str(exc), start)

        await get_token_budget_gate().record(request, response)
        return response

    @abstractmethod
    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        """
        Provider-specific chat completion implementation.

        Implementations must not raise — errors are returned via
        ``LLMResponse.error`` so the registry can perform fallback.

        Args:
            request: Standardized request object.

        Returns:
            LLMResponse with content populated, or error field set.
        """

    @abstractmethod
    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        """
        Stream a chat completion, yielding text chunks as they arrive.

        Args:
            request: Standardized request object.

        Yields:
            String chunks of the generated text.
        """

    @abstractmethod
    async def is_available(self) -> bool:
        """
        Return True if the provider is reachable and properly configured.

        This is used by the registry before dispatching a request and must
        be cheap (single lightweight check, no billable inference).
        """

    @abstractmethod
    async def list_models(self) -> List[str]:
        """Return the list of model identifiers available via this provider."""

    def get_stats(self) -> Dict[str, Any]:
        """Return basic request/error counters for monitoring."""
        return {
            "provider": self.provider_name,
            "total_requests": self._total_requests,
            "total_errors": self._total_errors,
            "error_rate": (self._total_errors / self._total_requests if self._total_requests else 0.0),
            "auth_strategy": type(self._auth_strategy).__name__ if self._auth_strategy else "none",
        }

    def model_sent_for(self, request: LLMRequest) -> str:
        """The model *request* is sent to: its own, else this provider's default (#23834)."""
        if request.model_name:
            return request.model_name
        configured = self._get_setting("default_model") or getattr(self, "default_model", "")
        return str(configured or hosted_default_model(self.provider_name))

    def endpoint_identity(self) -> str | None:
        """Where requests go, credentials masked: "" for the SDK's own endpoint, None when it cannot be told."""
        url = endpoint_without_credentials(provider_base_url(self) or "")
        if url is None:
            return None
        return f"{url} {self._get_setting('region') or ''}".strip()

    def answers_with(self, request: LLMRequest) -> tuple[str, str] | None:
        """``(model, endpoint identity)`` that answer *request*, or None: then its reply is not shared (#23834)."""
        try:
            model, endpoint = self.model_sent_for(request), self.endpoint_identity()
        except Exception as exc:  # never the message: it can hold the address
            logger.debug("%s cannot say what answers a request: %s", self.provider_name, type(exc).__name__)
            return None
        return None if not model or endpoint is None else (model, endpoint)

    def _get_setting(self, key: str, default: Any = None) -> Any:
        """Safely retrieve a value from the settings dict."""
        return self.settings.get(key, default)

    async def _get_auth_token(self, session: Any = None) -> str | None:
        """Return a valid auth token via the active strategy, or None.

        Concrete providers call this instead of reading ``settings["api_key"]``
        directly so that OAuth / device-code / session auth is transparent.

        Args:
            session: SQLAlchemy ``AsyncSession`` required by vault-backed strategies
                     (``OAuthAuth``, ``DeviceCodeAuth``, ``SessionAuth``).

        Returns:
            Token string, or None when no auth strategy is configured (e.g. Ollama).

        Raises:
            ProviderAuthError: When a vault-backed strategy cannot obtain a token.
            TokenExpiredError: Subclass of the above — the credential is known
                dead (no refresh token / session expired), not merely unlucky.
                Marked ``needs_reauth`` (non-expiring) rather than the generic
                TTL-expiring degraded path (#15022) before re-raising.
        """
        if self._auth_strategy is None:
            return None
        try:
            token = await self._auth_strategy.resolve_token(session)
        except TokenExpiredError:
            await get_degradation_store().mark_degraded(self.provider_name, cause=DegradationCause.NEEDS_REAUTH)
            raise
        if self._auth_strategy.is_vault_backed():
            # A successful vault-backed resolve proves the credential is
            # valid again — clear any stale needs_reauth mark (#15022).
            # No-op when nothing was marked; skipped for StaticApiKeyAuth, which
            # can never have raised TokenExpiredError in the first place.
            await get_degradation_store().clear(self.provider_name)
        return token

    async def _signed_in_token(self) -> str | None:
        """The signed-in OAuth token for the current call, or None to use the API key (#19241).

        User's own token, then the org/system token; see
        ``llm_shared.provider_oauth_credentials``. Always None for a provider
        without sign-in, so callers can ask unconditionally.
        """
        from .provider_oauth_credentials import resolve_signed_in_token  # noqa: PLC0415  # lazy: DB stack

        return await resolve_signed_in_token(self.provider_name)

    def _headroom_http_client(self, default_client_cls: Any) -> Any | None:
        """An SDK httpx client that harvests rate-limit headers off every response (#15026).

        *default_client_cls* is the SDK's own ``DefaultAsyncHttpxClient`` so its
        timeouts/limits are kept; only a ``response`` event hook is added. The
        hook fires for success, 429 and streaming responses alike, and issues no
        request of its own. Returns ``None`` -- the SDK builds its own client --
        for a provider whose header spelling is unmapped or an SDK without the
        class, so absence is "no harvesting", never a failure.
        """
        if default_client_cls is None or not has_header_mapping(self.provider_name):
            return None

        async def _on_response(response: Any) -> None:
            self._harvest_headroom(response.headers)

        return default_client_cls(event_hooks={"response": [_on_response]})

    def _harvest_headroom(self, headers: Any) -> None:
        """Record the headroom *headers* carry; never raises, never blocks the response.

        The store write is scheduled fire-and-forget so the response path pays
        only for parsing a handful of header lookups.
        """
        try:
            observations = parse_rate_limit_headers(self.provider_name, headers)
            if not observations:
                return
            fire_and_forget(self._record_headroom(observations), name="quota-headroom-harvest")
        except Exception:
            logger.debug("quota_headroom: harvest skipped for %s", self.provider_name, exc_info=True)

    async def _record_headroom(self, observations: List[Any]) -> None:
        store = get_quota_headroom_store()
        for obs in observations:
            await store.record(
                self.provider_name,
                obs.window,
                limit=obs.limit,
                remaining=obs.remaining,
                resets_at=obs.resets_at,
                source=obs.source,
            )

    def _build_provider_metadata(
        self,
        model_api_name: str,
        api_kwargs_applied: Dict[str, Any],
        total_tokens: int | None = None,
    ) -> Dict[str, Any]:
        """
        Build the standard ``provider_metadata`` dict for an LLMResponse.

        Args:
            model_api_name:    Exact model name sent to the API (may differ from
                               request.model_name after aliasing or fallback).
            api_kwargs_applied: Merged kwargs actually sent to the provider API.
            total_tokens:      Total token count from the response usage, or None.

        Returns:
            Dict suitable for ``LLMResponse.provider_metadata``.
        """
        metadata: Dict[str, Any] = {
            "provider": self.provider_name,
            "model_api_name": model_api_name,
            "api_kwargs_applied": api_kwargs_applied,
        }
        if total_tokens is not None:
            metadata["total_tokens"] = total_tokens
        return metadata


__all__ = ["BaseProvider", "ProviderAuthError"]
