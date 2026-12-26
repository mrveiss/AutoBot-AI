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

from config.loader import ConfigFileUnloadableError
from services.config_masks import MaskedValueError


def register_config_file_handlers(app: FastAPI) -> None:
    """Map ``ConfigFileUnloadableError`` onto a 500 carrying its message (409 is the stale-settings answer)."""

    @app.exception_handler(ConfigFileUnloadableError)
    async def _config_file_unloadable(request: Request, exc: ConfigFileUnloadableError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    @app.exception_handler(MaskedValueError)
    async def _masked_value(request: Request, exc: MaskedValueError) -> JSONResponse:
        """A save that would have stored a redaction mask (#23716); the message names the key only."""
        return JSONResponse(status_code=400, content={"detail": str(exc)})
