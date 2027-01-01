# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Answer a write refused over a config file that cannot be loaded with its message (#23738).

``ConfigFileUnloadableError`` passes through ``with_error_handling``, so every route says which file to repair.
The message holds the file name only; the path is in the log.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import safe_log_text
from config.config_masks import MaskedValueError
from config.config_removal import ConfigRemovalRefused
from config.loader import ConfigFileUnloadableError

logger = get_logger(__name__)


def register_config_file_handlers(app: FastAPI) -> None:
    """Map ``ConfigFileUnloadableError`` onto a 500 carrying its message (409 is the stale-settings answer)."""

    @app.exception_handler(ConfigFileUnloadableError)
    async def _config_file_unloadable(request: Request, exc: ConfigFileUnloadableError) -> JSONResponse:
        logger.error("config file not written on %s %s: %s", request.method, request.url.path, safe_log_text(exc))
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    @app.exception_handler(MaskedValueError)
    async def _masked_value(request: Request, exc: MaskedValueError) -> JSONResponse:
        """A save that would have stored a redaction mask (#23716); the message names the key only."""
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(ConfigRemovalRefused)
    async def _removal_refused(request: Request, exc: ConfigRemovalRefused) -> JSONResponse:
        """A save or rollback that would remove a stored credential (#23908); the message names keys only."""
        return JSONResponse(status_code=400, content={"detail": str(exc)})
