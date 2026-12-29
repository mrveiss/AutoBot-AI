# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Users API Endpoints

REST API for user management operations.

Authorization for the six routes #15738 found checking no role or ownership:
creating and deleting accounts and assigning or revoking roles is admin-only,
matching the SLM backend's ``ADMIN_USERS_WRITE`` gate on the same capability.
Reading and updating one account is self-or-admin, the shape #15743
established for change-password. Both gates are declared dependencies, so
``user_management_route_posture_test.py`` can see them (#15737).
"""

import uuid
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.schemas_agent import (
    RoleAssignmentResponse,
    RoleUpdateRequest,
    RoleUpdateResponse,
    UserCreatedResponse,
    UserDeletedResponse,
    UserSearchResponse,
    UserSearchResult,
)
from api.user_management.dependencies import (
    _is_platform_admin_claim,
    _parse_uuid_safe,
    get_current_user,
    get_user_service,
    require_org_context,
    require_platform_admin,
    require_self_or_admin,
    user_management_route_marker,
)
from autobot_shared.http_refusal import duplicate_user_conflict
from autobot_shared.logging_manager import get_logger
from autobot_shared.models.pagination import PaginationParams
from autobot_shared.user_management.last_platform_admin import LastPlatformAdminError, refuse_last_platform_admin
from autobot_shared.user_management.revocation_outcome import (
    MEMBERSHIP_INCOMPLETE_MESSAGE,
    MEMBERSHIP_NOT_REPEATABLE_MESSAGE,
    RENAME_REVOCATION_INCOMPLETE_MESSAGE,
    REVOCATION_INCOMPLETE_MESSAGE,
    REVOCATION_NOT_REPEATABLE_MESSAGE,
    commit_or_503,
)
from autobot_shared.user_management.user_service_errors import (
    DuplicateUserError,
    ReservedUsernameError,
    SessionReassignError,
    UserLimitError,
    UserNotFoundError,
)
from user_management.schemas import (
    UserCreate,
    UserListResponse,
    UserResponse,
    UserUpdate,
)
from user_management.services import TenantContext, UserService

router = APIRouter(prefix="/users", tags=["Users"])
logger = get_logger(__name__)


# -------------------------------------------------------------------------
# User CRUD Endpoints
# -------------------------------------------------------------------------


@router.get(
    "",
    response_model=UserListResponse,
    summary="List users",
    description="List users with pagination and optional search filter.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def list_users(
    pagination: PaginationParams = Depends(),
    search: str | None = Query(None, description="Search by email, username, or name"),
    include_inactive: bool = Query(False, description="Include inactive users"),
    user_service: UserService = Depends(get_user_service),
):
    """List users with pagination."""
    users, total = await user_service.list_users(
        limit=pagination.limit,
        offset=pagination.offset,
        search=search,
        include_inactive=include_inactive,
    )

    return UserListResponse(
        users=[_user_to_response(user) for user in users],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.get(
    "/search",
    response_model=UserSearchResponse,
    summary="Search users for sharing",
    description=(
        "Search users in the caller's own organisation by name or username, for "
        "sharing dialogs. Requires login and an organisation context (#16279). "
        "Returns an empty list with available=False if the search fails. Issue #2072."
    ),
)
async def search_users_for_sharing(
    q: str = Query("", description="Search query (name or username)"),
    limit: int = Query(10, ge=1, le=50, description="Maximum results"),
    _org: TenantContext = Depends(require_org_context),
    user_service: UserService = Depends(get_user_service),
) -> UserSearchResponse:
    """Search the caller's own organisation by name/username for the knowledge sharing dialog.

    #16279: this route used to need no login. It searched through a hand-built
    platform-admin context with no org, so an anonymous caller could list names
    from every organisation.

    Now ``require_org_context`` demands a logged-in caller with an org, and
    answers 400 without one. ``get_user_service`` carries that same tenant
    context, and its ``apply_tenant_filter`` confines the query to the
    caller's org.
    """
    return await _search_users_from_db(user_service, q, limit)


async def _search_users_from_db(user_service: UserService, q: str, limit: int) -> UserSearchResponse:
    """Run the search and shape the results for the sharing dialog (#2072: keeps the endpoint short)."""
    try:
        users, _ = await user_service.list_users(
            limit=limit, offset=0, search=q.strip() or None, include_inactive=False
        )
    except Exception:
        logger.exception("search_users_for_sharing: database query failed")
        return UserSearchResponse(users=[], available=False, message="User search temporarily unavailable")

    shown = Counter(user.full_name for user in users)
    results = [
        # #13957: full_name is the canonical rule. Two people of one name are told apart by username (#18906).
        UserSearchResult(
            id=str(user.id),
            name=user.full_name if shown[user.full_name] == 1 else f"{user.full_name} ({user.username})",
        )
        for user in users
    ]
    logger.debug("search_users_for_sharing: found %d results for %r", len(results), q)
    return UserSearchResponse(users=results, available=True, message="")


def _user_write_refusal(exc: ReservedUsernameError | DuplicateUserError | UserLimitError) -> HTTPException:
    """The HTTP refusal for a create or update the user service rejected.

    A reserved name is a 400 (the schema refuses it first; this keeps a direct caller off a 500, #22420); a
    duplicate is a 409 naming the field, never its value (#15736). A full organization answers as it says (#24104).
    """
    if isinstance(exc, UserLimitError):
        return HTTPException(status_code=exc.status_code, detail=str(exc))
    if isinstance(exc, ReservedUsernameError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return duplicate_user_conflict(exc)


@router.post(
    "",
    response_model=UserCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create user",
    description="Create a new user account.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def create_user(
    user_data: UserCreate,
    user_service: UserService = Depends(get_user_service),
):
    """Create a new user."""
    try:
        user = await user_service.create_user(
            email=user_data.email,
            username=user_data.username,
            password=user_data.password,
            display_name=user_data.display_name,
            org_id=user_data.org_id,
            role_ids=user_data.role_ids,
        )

        return UserCreatedResponse(
            message=f"User '{user.username}' created successfully",
            user=_user_to_response(user),
        )

    except (ReservedUsernameError, DuplicateUserError, UserLimitError) as exc:  # admin-only (#15738, #15736)
        raise _user_write_refusal(exc)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user",
    description="Get the currently authenticated user's profile.",
    # Note: No user_management_route_marker - /me works in all modes
)
async def get_current_user_profile(
    current_user: dict = Depends(get_current_user),
    user_service: UserService = Depends(get_user_service),
):
    """Return the caller's stored profile (#18786).

    The row is looked up by the id the credential carries, as ``GET /{user_id}``
    does. A principal with no stored row (auth-disabled, env admin) has no
    profile to return, so it gets a 404 rather than an invented one.
    """
    if not current_user.get("username"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unable to identify current user",
        )

    raw_id = current_user.get("user_id") or current_user.get("id") or current_user.get("sub")
    user_id = _parse_uuid_safe(raw_id)
    user = await user_service.get_user(user_id) if user_id else None
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No stored profile for the current user",
        )

    response = _user_to_response(user)
    # The credential's claims, not the stored flag, decide admin (shared predicate).
    response.is_platform_admin = _is_platform_admin_claim(current_user)
    return response


@router.get(
    "/{user_id}",
    response_model=UserResponse,
    summary="Get user",
    description="Get a specific user by ID.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_self_or_admin),
    ],
)
async def get_user(
    user_id: uuid.UUID,
    user_service: UserService = Depends(get_user_service),
):
    """Get user by ID."""
    user = await user_service.get_user(user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User {user_id} not found",
        )

    return _user_to_response(user)


@router.patch(
    "/{user_id}",
    response_model=UserResponse,
    summary="Update user",
    description="Update a user's profile.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_self_or_admin),
    ],
)
async def update_user(
    user_id: uuid.UUID,
    user_data: UserUpdate,
    user_service: UserService = Depends(get_user_service),
):
    """Update user profile."""
    try:
        user = await user_service.update_user(
            user_id=user_id,
            email=user_data.email,
            username=user_data.username,
            display_name=user_data.display_name,
            bio=user_data.bio,
            avatar_url=user_data.avatar_url,
            preferences=user_data.preferences,
        )
        response = _user_to_response(user)
        await commit_or_503(user_service.session, RENAME_REVOCATION_INCOMPLETE_MESSAGE)  # a failed revocation is told
        return response

    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User {user_id} not found",
        )
    except (ReservedUsernameError, DuplicateUserError) as exc:  # self-or-admin (#15738): inherent to it (#15736)
        raise _user_write_refusal(exc)


@router.delete(
    "/{user_id}",
    response_model=UserDeletedResponse,
    summary="Delete user",
    description="Delete a user account (soft delete by default).",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def delete_user(
    user_id: uuid.UUID,
    hard_delete: bool = Query(False, description="Permanently delete user"),
    reassign_to: uuid.UUID | None = Query(None, description="Reassign the deleted user's memory records to this user"),
    user_service: UserService = Depends(get_user_service),
):
    """Delete user account, optionally reassigning memory ownership to *reassign_to*."""
    try:
        await user_service.delete_user(user_id, hard_delete=hard_delete, reassign_to=reassign_to)
        # A hard delete cannot be repeated (the rows are gone, a repeat answers 404): both answers say so (#20443).
        await commit_or_503(
            user_service.session,  # a failed revocation is answered, not only logged
            REVOCATION_NOT_REPEATABLE_MESSAGE if hard_delete else REVOCATION_INCOMPLETE_MESSAGE,
            membership_message=MEMBERSHIP_NOT_REPEATABLE_MESSAGE if hard_delete else MEMBERSHIP_INCOMPLETE_MESSAGE,
        )
        return UserDeletedResponse(
            message=f"User {user_id} deleted successfully",
        )

    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User {user_id} not found",
        )
    except SessionReassignError as exc:  # #20029: refused, so no session is left without an owner
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    except LastPlatformAdminError as exc:  # #21018
        raise await refuse_last_platform_admin(user_service.session, exc)


# -------------------------------------------------------------------------
# User Status Endpoints
# -------------------------------------------------------------------------


@router.post(
    "/{user_id}/activate",
    response_model=UserResponse,
    summary="Activate user",
    description="Activate a deactivated user account.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def activate_user(
    user_id: uuid.UUID,
    user_service: UserService = Depends(get_user_service),
):
    """Activate user account."""
    try:
        await user_service.activate_user(user_id)
        await commit_or_503(user_service.session)  # a failed membership-epoch bump is answered too (#20443)
        user = await user_service.get_user(user_id)
        return _user_to_response(user)

    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User {user_id} not found",
        )
    except UserLimitError as exc:  # #24104
        raise _user_write_refusal(exc)


@router.post(
    "/{user_id}/deactivate",
    response_model=UserResponse,
    summary="Deactivate user",
    description="Deactivate a user account.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def deactivate_user(
    user_id: uuid.UUID,
    user_service: UserService = Depends(get_user_service),
):
    """Deactivate user account."""
    try:
        await user_service.deactivate_user(user_id)
        await commit_or_503(user_service.session)  # a failed revocation is answered, not only logged (#20443)
        user = await user_service.get_user(user_id)
        return _user_to_response(user)

    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User {user_id} not found",
        )
    except SessionReassignError as exc:  # #20029
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    except LastPlatformAdminError as exc:  # #21018
        raise await refuse_last_platform_admin(user_service.session, exc)


# Password Management: split into api/user_management/password_change.py (#15743) --
# the account-takeover fix there needed a caller-identity gate of its own, and this
# file was already at the repo's file-size ceiling.


# -------------------------------------------------------------------------
# Role Management
# -------------------------------------------------------------------------


@router.post(
    "/{user_id}/roles/{role_id}",
    response_model=RoleAssignmentResponse,
    summary="Assign role",
    description=(
        "Assign a role to a user. Changes permissions only, " "never platform admin status (PUT /{user_id}/admin)."
    ),
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def assign_role(
    user_id: uuid.UUID,
    role_id: uuid.UUID,
    user_service: UserService = Depends(get_user_service),
):
    """Assign role to user."""
    assigned = await user_service.assign_role(user_id, role_id)
    if not assigned:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Role already assigned to user",
        )

    return RoleAssignmentResponse(
        message="Role assigned successfully",
        role_id=role_id,
    )


@router.delete(
    "/{user_id}/roles/{role_id}",
    response_model=RoleAssignmentResponse,
    summary="Revoke role",
    description=(
        "Revoke a role from a user. Changes permissions only, " "never platform admin status (PUT /{user_id}/admin)."
    ),
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def revoke_role(
    user_id: uuid.UUID,
    role_id: uuid.UUID,
    user_service: UserService = Depends(get_user_service),
):
    """Revoke role from user."""
    revoked = await user_service.revoke_role(user_id, role_id)
    if not revoked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not assigned to user",
        )

    return RoleAssignmentResponse(
        message="Role revoked successfully",
        role_id=role_id,
    )


# -------------------------------------------------------------------------
# Role-by-name Management (#1801)
# -------------------------------------------------------------------------


@router.put(
    "/{user_id}/role",
    response_model=RoleUpdateResponse,
    summary="Set user role by name",
    description=(
        "Replace all system roles for a user with the named role (admin, user, readonly). "
        "Changes permissions only, never platform admin status (PUT /{user_id}/admin). "
        "Requires admin privilege. Issue #1801."
    ),
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def set_user_role(
    user_id: uuid.UUID,
    body: RoleUpdateRequest,
    user_service: UserService = Depends(get_user_service),
):
    """Set a user's system role by name, replacing previous system role assignments."""
    from sqlalchemy import delete, select

    from user_management.models.role import Role, UserRole

    user = await user_service.get_user(user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User {user_id} not found",
        )

    # Resolve target role from system roles
    session = user_service.session
    target_role_result = await session.execute(select(Role).where(Role.name == body.role, Role.is_system.is_(True)))
    target_role = target_role_result.scalar_one_or_none()
    if not target_role:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"System role '{body.role}' not found",
        )

    # Remove all existing system role assignments for this user
    system_role_ids_result = await session.execute(select(Role.id).where(Role.is_system.is_(True)))
    system_role_ids = [r for (r,) in system_role_ids_result.all()]
    if system_role_ids:
        await session.execute(
            delete(UserRole).where(
                UserRole.user_id == user_id,
                UserRole.role_id.in_(system_role_ids),
            )
        )
        await session.flush()

    # Assign the new role
    await user_service.assign_role(user_id, target_role.id)

    return RoleUpdateResponse(
        message=f"Role updated to '{body.role}' for user {user.username}",
        username=user.username,
        role=body.role,
    )


# -------------------------------------------------------------------------
# Helper Functions
# -------------------------------------------------------------------------


def _user_to_response(user) -> UserResponse:
    """Convert User model to UserResponse schema."""
    from user_management.schemas.user import RoleResponse

    roles = []
    if hasattr(user, "roles") and user.roles:
        for user_role in user.roles:
            if hasattr(user_role, "role") and user_role.role:
                roles.append(
                    RoleResponse(
                        id=user_role.role.id,
                        name=user_role.role.name,
                        description=user_role.role.description,
                        is_system=user_role.role.is_system,
                    )
                )

    return UserResponse(
        id=user.id,
        email=user.email,
        username=user.username,
        display_name=user.display_name,
        bio=user.bio,
        avatar_url=user.avatar_url,
        org_id=user.org_id,
        is_active=user.is_active,
        is_verified=user.is_verified,
        mfa_enabled=user.mfa_enabled,
        is_platform_admin=user.is_platform_admin,
        preferences=user.preferences or {},
        roles=roles,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )
