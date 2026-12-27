# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Analytics Middleware for AutoBot
Automatically tracks API calls for pattern analysis and performance monitoring

Issue #9035: Respects telemetry opt-out configuration
"""

import asyncio
import time
from typing import Awaitable, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from autobot_shared.logging_manager import get_logger
from services.telemetry_settings import get_telemetry_settings

logger = get_logger(__name__)


#: Stored in place of a path no route matched: a raw path can carry ids, names or tokens (#21684).
UNRESOLVED_ROUTE = "unresolved"


class AnalyticsMiddleware(BaseHTTPMiddleware):
    """Middleware to automatically track API calls for analytics"""

    def __init__(self, app, analytics_controller=None, count_call: Callable[..., Awaitable[None]] | None = None):
        """``analytics_controller`` records each call; ``count_call(endpoint, method, status)`` counts it (#23835)."""
        super().__init__(app)
        self.analytics_controller = analytics_controller
        self.count_call = count_call
        self.tracked_paths = {"/api/", "/docs", "/redoc"}
        self._background_tasks: set = set()

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        """Track API calls and response times (Issue #9035: respects the telemetry opt-out)."""
        # The persisted opt-out, read per request so an admin's choice applies at once (#9035, #21684)
        if not get_telemetry_settings()["enabled"]:
            return await call_next(request)

        endpoint = str(request.url.path)
        if not any(endpoint.startswith(path) for path in self.tracked_paths):
            return await call_next(request)

        start_time = time.time()
        try:
            response = await call_next(request)
        except Exception as e:
            # The route template, never the raw path (it can carry ids or tokens); the exception text is as before
            logger.error("Error processing %s %s: %s", request.method, self._template(request), e)
            self._track(request, endpoint, time.time() - start_time, 500)
            raise

        response_time = time.time() - start_time
        self._track(request, endpoint, response_time, response.status_code)
        response.headers["X-Response-Time"] = f"{response_time:.3f}s"
        response.headers["X-Tracked-Analytics"] = "true"
        return response

    @staticmethod
    def _template(request: Request) -> str:
        """The matched route template, or ``UNRESOLVED_ROUTE``: what is stored and logged instead of the raw path."""
        return getattr(request.scope.get("route"), "path", None) or UNRESOLVED_ROUTE

    def _track(self, request: Request, endpoint: str, response_time: float, status_code: int) -> None:
        """Record one call in the background, keyed by the route template when routing resolved one."""
        if not (self.analytics_controller and hasattr(self.analytics_controller, "track_api_call")):
            return
        if not get_telemetry_settings()["enabled"]:  # re-checked: the opt-out may have landed mid-request
            return
        task = asyncio.create_task(
            self._track_call_async(self._template(request), response_time, status_code, request.method)
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _track_call_async(self, endpoint: str, response_time: float, status_code: int, method: str):
        """Track API call asynchronously"""
        try:
            full_endpoint = f"{method} {endpoint}"
            await self.analytics_controller.track_api_call(full_endpoint, response_time, status_code)
        except Exception as e:
            # Don't let analytics tracking errors affect the main request
            logger.debug("Analytics tracking failed for %s: %s", endpoint, e)
        if self.count_call:  # after the record, and also when that failed: the call was made either way
            await self.count_call(endpoint, method, status_code)


def create_analytics_middleware(analytics_controller=None):
    """Factory function to create analytics middleware with injected controller."""

    def middleware_factory(app):
        """Create analytics middleware instance for the given app."""
        return AnalyticsMiddleware(app, analytics_controller)

    return middleware_factory
