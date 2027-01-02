# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Natural Language Database API (Issue #723)

FastAPI router providing endpoints for natural language to SQL query
capabilities via the Vanna.ai integration.

Endpoints:
- POST /nl-database/query         - Execute NL query against a database
- GET  /nl-database/schema        - Get info about trained database schemas
- POST /nl-database/train         - Train on an external database schema
- GET  /nl-database/history       - Retrieve query history

Every route is for administrators.
"""

import asyncio
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.schemas_agent import NLDatabaseSchemaResponse
from api.schemas_knowledge import (
    NLQueryRequest,
    NLQueryResponse,
    TrainRequest,
    TrainResponse,
)
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_principal_id
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.status_enums import SecretType
from security.secrets_store_reader import secret_log_ref
from services.nl_database_service import get_nl_database_service

logger = get_logger(__name__)

router = APIRouter(dependencies=[Depends(check_admin_permission)])

DB_ENTRY_REFUSED_CODE = "database_entry_refused"
NL_QUERY_FAILED_CODE = "database_question_failed"
NL_TRAIN_FAILED_CODE = "database_training_failed"
_DB_ENTRY_REFUSED_MESSAGE = "The selected credential cannot be used for a database question."
# Id of the local database's schema.
_LOCAL_DB_ID = "local"


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _failure(status_code: int, code: str, message: str) -> HTTPException:
    """A refusal or failure as the client reads it: a code and a fixed sentence."""
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


async def _read_database_secret(db_secret_id: str) -> tuple[str | None, str | None]:
    """``(address, None)``, or ``(None, reason)`` for an entry that may not be used; the reason is for the log only.

    The caller's right to read secrets is the router's ``check_admin_permission``; the chat scope is the store's.
    """
    try:
        from api.secrets import get_secrets_manager

        # `get_secret` is a blocking (file-I/O) call, so it goes through
        # asyncio.to_thread rather than being awaited directly, matching every other call site in the
        # backend (see api/secrets.py's own `_get_secret_dual_read`).
        secret = await asyncio.to_thread(get_secrets_manager().get_secret, db_secret_id, chat_id=None)
        if secret is None:
            return None, "no such entry"
        if secret.get("type") != SecretType.DATABASE_URL.value:
            return None, "the entry is not a database address"
        return secret["value"], None
    except Exception as exc:
        # The store's own refusal carries no errno; one from the operating system does, and is a failure.
        if isinstance(exc, PermissionError) and exc.errno is None:
            return None, "the store refused the read (chat-scoped entry)"
        logger.error("Failed to resolve database secret: %s", describe_failure(exc))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve database credentials",
        ) from exc


async def _resolve_db_url(db_secret_id: str | None) -> str | None:
    """
    Resolve a database URL from a secret ID (Issue #723).

    Args:
        db_secret_id: Secret ID from the secrets manager, or None for local DB

    Returns:
        Database URL string, or None if using local DB

    Raises:
        HTTPException: 400 when the entry cannot be used (#24576).
    """
    if db_secret_id is None:
        return None
    db_url, reason = await _read_database_secret(db_secret_id)
    if reason is None:
        return db_url
    logger.warning("Refused a database credential (ref: %s): %s", secret_log_ref(db_secret_id), reason)
    raise _failure(status.HTTP_400_BAD_REQUEST, DB_ENTRY_REFUSED_CODE, _DB_ENTRY_REFUSED_MESSAGE)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/query",
    response_model=NLQueryResponse,
    summary="Execute natural language database query",
    description=(
        "Converts a natural language question into SQL using Vanna.ai "
        "and executes it against the specified database. "
        "Only read-only queries (SELECT) are permitted."
    ),
    tags=["nl-database"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="nl_query",
    error_code_prefix="NL_DATABASE",
)
async def nl_query(
    body: NLQueryRequest,
    current_user: dict = Depends(get_current_user),
) -> NLQueryResponse:
    """Execute a natural language query against a database."""
    service = get_nl_database_service()
    user_id = require_principal_id(current_user)

    db_url = await _resolve_db_url(body.db_secret_id)

    result = await service.query(
        question=body.question,
        db_url=db_url,
        db_id=body.db_id,
        user_id=user_id,
    )

    if result.get("error"):
        raise _failure(status.HTTP_422_UNPROCESSABLE_CONTENT, NL_QUERY_FAILED_CODE, result["error"])

    return NLQueryResponse(**result)


@router.get(
    "/schema",
    summary="Get trained database schema information",
    description="Returns metadata about databases the NL service has been trained on.",
    tags=["nl-database"],
    response_model=NLDatabaseSchemaResponse,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_schema",
    error_code_prefix="NL_DATABASE",
)
async def get_schema(
    current_user: dict = Depends(get_current_user),
) -> Dict[str, Any]:
    """Get information about trained database schemas."""
    service = get_nl_database_service()
    return await service.get_schema_info()


@router.post(
    "/train",
    response_model=TrainResponse,
    summary="Train on external database schema",
    description=(
        "Fetches the schema from an external database (via secrets manager) "
        "and trains the NL service for improved SQL generation."
    ),
    tags=["nl-database"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="train_on_db",
    error_code_prefix="NL_DATABASE",
)
async def train_on_db(
    body: TrainRequest,
    current_user: dict = Depends(get_current_user),
) -> TrainResponse:
    """Train the NL service on an external database schema."""
    if body.db_id == _LOCAL_DB_ID:
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST)
    service = get_nl_database_service()

    db_url = await _resolve_db_url(body.db_secret_id)
    if db_url is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="db_secret_id is required for training on external databases",
        )

    result = await service.train_on_external_db(
        db_url=db_url,
        db_id=body.db_id,
        db_type=body.db_type,
    )
    if not result.get("success"):
        raise _failure(status.HTTP_422_UNPROCESSABLE_CONTENT, NL_TRAIN_FAILED_CODE, result["error"])
    return TrainResponse(**result)


@router.get(
    "/history",
    summary="Get query history",
    description="Retrieve the history of natural language queries executed by the current user.",
    tags=["nl-database"],
    response_model=List[Dict[str, Any]],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_history",
    error_code_prefix="NL_DATABASE",
)
async def get_history(
    limit: int = Query(default=50, ge=1, le=500, description="Max entries to return"),
    current_user: dict = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    """Retrieve query history for the current user."""
    service = get_nl_database_service()
    user_id = require_principal_id(current_user)
    return await service.get_query_history(user_id=user_id, limit=limit)
