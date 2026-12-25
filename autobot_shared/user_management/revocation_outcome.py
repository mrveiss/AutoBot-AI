# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tell the caller of a deactivating or deleting route whether the revocation took effect (#20443, option B).

The revocation marker is written after the commit. In the session-scope dependency that happens after
the route has answered, so a failed write reached only the server log and the caller was told 200.
A route that deactivates or deletes commits through :func:`commit_reporting_revocation` instead, so it
learns of the failure while it can still answer.

The change stays committed. The answer is 503 (not 500: nothing is broken in the request, a store is
unavailable) when either the revocation marker (:class:`PasswordEpochWriteError`) or the membership-epoch bump
(:class:`MembershipEpochBumpError`, the team-lookup cache invalidation) could not be written. The marker's
message says existing sessions may not have been revoked; the bump's says the team-lookup caches may be stale;
if both failed the revocation message wins. Repeating
the request is safe and re-attempts the marker: deactivating an inactive account or organisation queues it
again, and so does deleting one that was soft-deleted. A hard-deleted account or organisation cannot be
retried, because its rows and usernames are gone, and neither can a rename, because the old name is no longer
known; those tokens stay live until they expire, and the rename's answer says so.
"""

import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.db_session import PostCommitCallbackError, commit_and_run_post_commit
from autobot_shared.membership_epoch import MembershipEpochBumpError
from autobot_shared.user_management.password_epoch import PasswordEpochWriteError
from autobot_shared.user_management.user_service_errors import UserNotFoundError

#: What the caller is told; no username, store name or count (the server log has them).
REVOCATION_INCOMPLETE_MESSAGE = (
    "The change was applied, but existing sessions may not have been revoked. "
    "Repeat the request to retry the revocation."
)

#: The access change is saved but the team-lookup caches were not told (the membership-epoch bump failed).
MEMBERSHIP_INCOMPLETE_MESSAGE = (
    "The change was applied, but team access caches may not have been invalidated. "
    "Repeat the request to retry the invalidation."
)

#: A deletion cannot be repeated (a hard-deleted row is gone and a soft-deleted team is no longer found, so a
#: repeat answers 404): the caches expire on their own.
MEMBERSHIP_NOT_REPEATABLE_MESSAGE = (
    "The deletion was applied, but team access caches may not have been invalidated. "
    "They expire on their own; do not repeat the request."
)

#: A hard delete cannot be repeated (the account or organisation and its username are gone, a repeat answers 404):
#: the sessions it held end when they expire.
REVOCATION_NOT_REPEATABLE_MESSAGE = (
    "The deletion was applied, but existing sessions may not have been revoked. "
    "They end when they expire; do not repeat the request."
)

#: A member removal cannot be repeated (the membership row is gone, a repeat answers 400).
MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE = (
    "The removal was applied, but team access caches may not have been invalidated. "
    "They expire on their own; do not repeat the request."
)

#: A rename cannot be retried: repeating it changes nothing, so no marker for the old name is queued.
RENAME_REVOCATION_INCOMPLETE_MESSAGE = (
    "The change was applied, but sessions issued under the old username may not have been revoked. "
    "They end when they expire."
)


#: A password change whose revocation could not be written before the commit, so it was rolled back (#23797).
CHANGE_ROLLED_BACK_MESSAGE = "Password not changed: the sessions opened with it could not be ended. Try again."

#: A committed password change whose second revocation write failed (#23797).
CHANGE_REVOCATION_INCOMPLETE_MESSAGE = (
    "The password was changed, but sessions opened with the old one may not all have ended. "
    "Sign in with the new password and change it again to end them."
)


class RevocationIncompleteError(RuntimeError):
    """The change committed but a revocation marker could not be recorded."""


class MembershipInvalidationIncompleteError(RevocationIncompleteError):
    """The change committed but the membership-epoch bump failed (and no revocation marker did)."""


async def commit_reporting_revocation(session: AsyncSession) -> None:
    """Commit and run the post-commit callbacks; raise :class:`RevocationIncompleteError` if a marker failed.

    A failed membership-epoch bump raises :class:`MembershipInvalidationIncompleteError`; if a marker failed
    too, the revocation error wins. A ``PostCommitCallbackError`` holding a marker or bump error plus unrelated
    errors also answers as incomplete (each failure was already logged by ``_run_post_commit_callbacks``); one
    holding only unrelated errors propagates as it was.
    """
    try:
        await commit_and_run_post_commit(session)
    except PostCommitCallbackError as exc:
        if any(isinstance(error, PasswordEpochWriteError) for error in exc.errors):
            raise RevocationIncompleteError(REVOCATION_INCOMPLETE_MESSAGE) from exc
        if any(isinstance(error, MembershipEpochBumpError) for error in exc.errors):
            raise MembershipInvalidationIncompleteError(MEMBERSHIP_INCOMPLETE_MESSAGE) from exc
        raise


async def commit_or_503(
    session: AsyncSession,
    message: str = REVOCATION_INCOMPLETE_MESSAGE,
    *,
    membership_message: str = MEMBERSHIP_INCOMPLETE_MESSAGE,
) -> None:
    """:func:`commit_reporting_revocation`, answering an incomplete revocation as HTTP 503.

    *message* is the 503 detail for a failed revocation marker; *membership_message* the detail for a failed
    membership-epoch bump (a hard delete passes the one that says not to repeat).
    """
    try:
        await commit_reporting_revocation(session)
    except MembershipInvalidationIncompleteError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=membership_message) from exc
    except RevocationIncompleteError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=message) from exc


async def reset_password_or_refuse(
    user_service: Any, session: AsyncSession, user_id: uuid.UUID, payload: Any
) -> dict[str, str]:
    """An admin's password reset for *user_id*, committed before it answers; *payload* is a ``PasswordChange``.

    The one body of the SLM's two reset routes, one per user database (#23797). 404 for no such user, 503 when
    the old sessions cannot be ended; the detail says whether the password changed.
    """
    try:
        await user_service.change_password(
            user_id=user_id,
            current_password=payload.current_password,
            new_password=payload.new_password,
            require_current=False,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="User not found") from exc
    except PasswordEpochWriteError as exc:  # raised before the commit: the session scope rolls back
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=CHANGE_ROLLED_BACK_MESSAGE) from exc
    await commit_or_503(session, CHANGE_REVOCATION_INCOMPLETE_MESSAGE)  # a failed second revocation is answered
    return {"message": "Password updated successfully"}
