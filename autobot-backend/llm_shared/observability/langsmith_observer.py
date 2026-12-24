# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
LangSmithObserver — record LLM inference runs in LangSmith (GH#9012).

Import guard: the `langsmith` package is optional.  The backend starts cleanly
when the package is absent and no LangSmith key is stored in the vault (#23412).
"""

from __future__ import annotations

import uuid

from autobot_shared.logging_manager import get_logger

from .guarded_session import GuardedTracingSession
from .tracing_config import LangSmithTracingConfig
from .tracing_policy import destination_allowed, trace_ident, trace_messages, trace_text

logger = get_logger(__name__)


class LangSmithObserver:
    """Post a LangSmith run record for every LLM inference call."""

    def __init__(self, config: LangSmithTracingConfig, *, destination_pending: bool = False) -> None:
        try:
            import langsmith
        except ImportError as exc:
            raise RuntimeError("langsmith package not installed — run: pip install langsmith>=0.1.0") from exc

        self._langsmith = langsmith
        self._config = config
        self._client = None
        self._client_key: str | None = None
        self._destination_pending = destination_pending  # registration had no key to decide about
        self._destination_refused = False
        if config.key_known:  # else the first request reads it: never at import
            self._refresh_client()
        self._project = config.project
        self._pending: dict[str, str] = {}

    def _refresh_client(self) -> bool:
        """Build the client from the vaulted key, rebuilding when it rotated (#23412); False when there is none."""
        key = self._config.api_key
        if key != self._client_key:
            # Egress gap (#20144): langsmith builds a separate httpx sub-client for its v2 openapi APIs
            # (_get_langsmith_api*), which bypasses Session.send and so GuardedTracingSession. This
            # observer therefore only calls create_run/update_run; a test pins that set of calls.
            # Drop the old client first: if the rebuild raises, the rotated-out key must not stay in use.
            self._client, self._client_key = None, None
            if key and self._destination_pending:
                self._decide_destination()
            if key and not self._destination_refused:
                self._client = self._langsmith.Client(
                    api_url=self._config.api_url, api_key=key, session=GuardedTracingSession()
                )
            self._client_key = key
        return self._client is not None

    def _decide_destination(self) -> None:
        """Make and log the decision registration deferred; a refused or failed one builds no client."""
        try:
            self._destination_refused = not destination_allowed("langsmith", self._config.api_url)
        except Exception as exc:  # noqa: BLE001 -- the registry discards observer errors, so say it here
            self._destination_refused = True
            logger.warning("LLM tracing for langsmith disabled (%s)", type(exc).__name__)
        self._destination_pending = False

    async def on_request(self, request, metadata: dict) -> None:
        if not self._refresh_client():
            return
        self._evict_overflow()
        run_id = str(uuid.uuid4())
        self._client.create_run(
            id=run_id,
            name="llm.inference",
            run_type="llm",
            inputs={"messages": trace_messages(request.messages)},
            extra={
                "metadata": {
                    "agent_id": trace_ident(request.metadata.get("agent_id")),
                    "run_id": trace_ident(request.metadata.get("run_id")),
                }
            },
            project_name=self._project,
        )
        self._pending[request.request_id] = run_id

    async def on_response(self, response, latency_ms: float, cost: float) -> None:
        run_id = self._pending.pop(response.request_id, None)
        if run_id is None or not self._refresh_client():
            return
        self._client.update_run(
            run_id,
            outputs={"content": trace_text(response.content)},
            extra={"usage": response.usage, "latency_ms": latency_ms},
        )

    async def on_error(self, exc: Exception, request) -> None:
        run_id = self._pending.pop(request.request_id, None)
        if run_id is not None and self._refresh_client():
            self._client.update_run(run_id, error=trace_text(str(exc)))

    def flush(self) -> None:
        pass  # langsmith client flushes automatically

    def _evict_overflow(self) -> None:
        # Called before insert: >= keeps the dict capped at 1000 entries.
        # A strict > let it settle at 1001 (off-by-one, issue #11834).
        if len(self._pending) >= 1000:
            logger.warning(
                "LangSmithObserver: _pending overflow (%d entries) — evicting oldest",
                len(self._pending),
            )
            oldest_key = next(iter(self._pending))
            self._pending.pop(oldest_key, None)
