# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin API: MCP client token management (Issue #6453).

Endpoints:
    POST   /api/mcp/tokens         — generate a new scoped MCP client token
    GET    /api/mcp/tokens         — list active tokens (masked secret + last-used)
    DELETE /api/mcp/tokens/{token_id} — revoke a token
    GET    /api/mcp/token-rekey    — how many tokens are stored in the older form
    POST   /api/mcp/token-rekey/requests — PROPOSE storing them as a digest (#22818)

Access: admin or superadmin role required.

Token secrets are stored as a digest; the Redis layout is in ``services/mcp_client_tokens.py``. The proposal
changes nothing: the tokens are re-keyed only after an administrator approves it in the Approvals inbox (#17038).
"""

import secrets
import time
import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_cleanup_proposals import CleanupRequestResponse, CleanupStatus
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from services.audit.taxonomy import AuditAction
from services.kb_cleanup_proposals import cleanup_proposal, create_proposal_once, record_cleanup_proposed
from services.mcp_admin_access import names_an_account
from services.mcp_client_tokens import CODE_SCOPE, list_tokens, older_form_ids, remove_token, store_token
from services.mcp_token_rekey_action import ACTION, RESOURCE, register_mcp_token_rekey_action

logger = get_logger(__name__)

router = APIRouter(prefix="/mcp", tags=["mcp", "admin", "mcp-tokens"])

_VALID_SCOPES = {"kb", "memory", "agents", CODE_SCOPE}
_SECRET_BYTES = 32  # 256-bit entropy
#: An SLM console session is no AutoBot account: its sign-in carries a login name and no account id.
_NO_ACCOUNT = "Sign in to AutoBot to mint a token with the code scope"

# One proposal covers every token; the database admits one pending row per scope value.
_SCOPE_KEY = "scope"
_SCOPE_ALL = "all"

# Registered at this router's import time so the handler exists before any approve() can reach it.
register_mcp_token_rekey_action()


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class CreateTokenRequest(BaseModel):
    scopes: List[str] = Field(
        ...,
        description=(
            "List of scopes: kb, memory, agents, code. The code scope is per "
            "source: source_id is required, and a code tool checks the person "
            "who minted the token at each call: it serves the sources that "
            "person may read, while they are an administrator."
        ),
    )
    label: str = Field(default="", description="Human-readable label for this token")


class TokenRecord(BaseModel):
    token_id: str
    label: str
    scopes: List[str]
    created_at: float
    last_used: float | None
    masked_secret: str  # fixed-width; token_id and label identify the token (#18221)
    mint_again: bool  # it has the code scope and names no account as its minter (#22437)


class CreateTokenResponse(BaseModel):
    token_id: str
    token: str  # full "<secret>:<scopes>" — shown once, never again
    scopes: List[str]
    label: str


class ListTokensResponse(BaseModel):
    tokens: List[TokenRecord]
    count: int


class RevokeTokenResponse(BaseModel):
    revoked: bool
    token_id: str


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _get_redis():
    """Return async Redis client or raise 503."""
    redis = await get_async_redis_client(database="main")
    if redis is None:
        raise HTTPException(status_code=503, detail="Redis unavailable")
    return redis


def _minter_id(current_user: dict, scopes: List[str]) -> str | None:
    """The account id to record as the minter; None without one.

    The code scope needs one: 403 without it, as the web client ends a session on a 401.

    ``sub`` is left out: it can hold the login name.
    """
    account_id = resolve_principal_id({claim: current_user.get(claim) for claim in ("id", "user_id")})
    if not account_id and CODE_SCOPE in scopes:
        raise HTTPException(status_code=403, detail=_NO_ACCOUNT)
    return account_id or None


# ---------------------------------------------------------------------------
# POST /api/mcp/tokens
# ---------------------------------------------------------------------------


@router.post("/tokens", response_model=CreateTokenResponse, status_code=201)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_mcp_token",
    error_code_prefix="MCP",
)
async def create_mcp_token(
    body: CreateTokenRequest,
    _admin: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
) -> CreateTokenResponse:
    """Generate a new scoped MCP client token.

    The full token string (``<secret>:<scopes>``) is returned **once** in the
    response; its secret is stored as a digest.  Callers must save the token
    immediately.

    Valid scopes: ``kb``, ``memory``, ``agents``, ``code``.  The ``code``
    scope is per source: ``source_id`` is required, and a code tool checks
    the person who minted the token at each call (#22437).
    """
    invalid = set(body.scopes) - _VALID_SCOPES
    if invalid:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid scopes: {sorted(invalid)}. Allowed: {sorted(_VALID_SCOPES)}",
        )
    if not body.scopes:
        raise HTTPException(status_code=422, detail="At least one scope is required")

    secret = secrets.token_hex(_SECRET_BYTES)
    token_id = secrets.token_hex(8)  # 16-char hex ID
    scopes = sorted(set(body.scopes))
    now = time.time()

    record = {
        "token_id": token_id,
        "scopes": scopes,
        "label": body.label,
        "created_at": now,
        "last_used": None,
        "minted_by": _minter_id(current_user, scopes),
    }

    await store_token(await _get_redis(), secret, record)

    token_string = f"{secret}:{','.join(scopes)}"
    logger.info(
        "mcp_token created token_id=%s scopes=%s label=%r",
        token_id,
        scopes,
        body.label,
    )
    return CreateTokenResponse(
        token_id=token_id,
        token=token_string,
        scopes=scopes,
        label=body.label,
    )


# ---------------------------------------------------------------------------
# GET /api/mcp/tokens
# ---------------------------------------------------------------------------


@router.get("/tokens", response_model=ListTokensResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_mcp_tokens",
    error_code_prefix="MCP",
)
async def list_mcp_tokens(
    _admin: bool = Depends(check_admin_permission),
) -> ListTokensResponse:
    """List all active MCP tokens.

    Secrets are masked so the response is safe to log and display in the admin
    UI.  ``mint_again`` marks a token with the code scope that does not name the
    account of its minter; with sign-in off there are no accounts, and any
    minter will do.
    """
    records = [
        TokenRecord(
            token_id=data["token_id"],
            label=data.get("label", ""),
            scopes=data.get("scopes", []),
            created_at=data["created_at"],
            last_used=data.get("last_used"),
            masked_secret=REDACTED_PLACEHOLDER,
            mint_again=CODE_SCOPE in data.get("scopes", []) and not names_an_account(data.get("minted_by")),
        )
        for data in await list_tokens(await _get_redis())
    ]
    records.sort(key=lambda r: r.created_at, reverse=True)
    return ListTokensResponse(tokens=records, count=len(records))


# ---------------------------------------------------------------------------
# DELETE /api/mcp/tokens/{token_id}
# ---------------------------------------------------------------------------


@router.delete("/tokens/{token_id}", response_model=RevokeTokenResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="revoke_mcp_token",
    error_code_prefix="MCP",
)
async def revoke_mcp_token(
    token_id: str = Path(..., description="Token ID to revoke"),
    _admin: bool = Depends(check_admin_permission),
) -> RevokeTokenResponse:
    """Revoke an MCP token by its ID.

    Removes the token record in every form, the id key, and the index entry.
    Revocation takes effect immediately — the next request using the token
    will be rejected by ``AutoBotMCPServer._validate_redis_token()``.
    """
    if not await remove_token(await _get_redis(), token_id):
        raise HTTPException(status_code=404, detail=f"Token not found: {token_id}")

    logger.info("mcp_token revoked token_id=%s", token_id)
    return RevokeTokenResponse(revoked=True, token_id=token_id)


# ---------------------------------------------------------------------------
# /api/mcp/token-rekey — propose storing the older tokens as a digest (#22818)
# ---------------------------------------------------------------------------


async def _create_rekey_proposal(
    service: ApprovalGateService, current_user: dict, approval_id: uuid.UUID, count: int
) -> Approval:
    """Audit-log, then create, the pending proposal (the audit row names the approval it precedes)."""
    await record_cleanup_proposed(
        approval_id, current_user, operation=AuditAction.MCP_TOKENS_REKEY_PROPOSED.value, resource=RESOURCE
    )
    return await service.create_approval(
        **cleanup_proposal(
            current_user,
            title="Store the older MCP client tokens as a digest",
            description=(
                f"{count} MCP client token(s) are stored in the older form. Approving stores their secrets as a "
                "digest, like those of new tokens. Every token keeps working. The tokens are looked up when this "
                "runs; no secret is shown."
            ),
            context={"action": ACTION, _SCOPE_KEY: _SCOPE_ALL},
            approval_id=approval_id,
        )
    )


@router.get("/token-rekey", response_model=CleanupStatus)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="mcp_token_rekey_status",
    error_code_prefix="MCP",
)
async def mcp_token_rekey_status(_admin: bool = Depends(check_admin_permission)) -> CleanupStatus:
    """How many tokens are stored in the older form. Read only."""
    return CleanupStatus(count=len(await older_form_ids(await _get_redis())), detail="")


@router.post("/token-rekey/requests", response_model=CleanupRequestResponse, status_code=201)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="propose_mcp_token_rekey",
    error_code_prefix="MCP",
)
async def propose_mcp_token_rekey(
    _admin: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> CleanupRequestResponse:
    """Propose storing every older token as a digest: a request, not a change. 409 when there is none."""
    if not (count := len(await older_form_ids(await _get_redis()))):
        raise HTTPException(status_code=409, detail="No MCP client token is stored in the older form")
    service = ApprovalGateService(session)
    approval = await create_proposal_once(
        service,
        ACTION,
        _SCOPE_KEY,
        _SCOPE_ALL,
        lambda approval_id: _create_rekey_proposal(service, current_user, approval_id, count),
        current_user=current_user,
        resource=RESOURCE,
    )
    return CleanupRequestResponse(approval_id=str(approval.id), status=approval.status, action=ACTION)
