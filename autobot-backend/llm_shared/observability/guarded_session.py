# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A ``requests.Session`` that applies the tracing egress policy to every send (#20144).

``requests`` sends each redirect hop through ``Session.send`` (``resolve_redirects`` calls
``self.send(..., allow_redirects=False)``), so one override checks the first request and every
hop. The check is :func:`tracing_policy.send_refusal`, run on each call, so a hostname that
resolves somewhere else later is judged on what it resolves to now.

Used by the LangSmith client, whose constructor accepts a ``session``. The client mounts its own
retry adapter on the session afterwards; that replaces transport adapters, not ``send``.

Known gap: langsmith also builds a separate httpx sub-client (from the session's config) for its
v2 openapi APIs. That path does not go through ``Session.send``, so this class does not cover it.
The observer only calls ``create_run``/``update_run``, which use the session; a test keeps it so.
"""

from __future__ import annotations

import requests

from autobot_shared.egress_allowlist import strict_origin
from autobot_shared.logging_manager import get_logger

from .tracing_policy import send_refusal

logger = get_logger(__name__)


class TracingEgressBlocked(requests.exceptions.RequestException):
    """A tracing request, or a redirect it followed, targeted a destination the policy refuses."""


class GuardedTracingSession(requests.Session):
    """Session that refuses any request or redirect hop the tracing policy does not allow."""

    def send(self, request: requests.PreparedRequest, **kwargs):
        reason = send_refusal(request.url or "")
        if reason:
            logger.warning("LLM tracing send to %s refused: %s", strict_origin(request.url) or "<invalid>", reason)
            raise TracingEgressBlocked(f"tracing send refused: {reason}")
        return super().send(request, **kwargs)
