# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The 409s both approval decision routes give about the version that was read (#23882)."""

from fastapi import HTTPException, status
from pydantic import BaseModel

from models.approval import DESTRUCTIVE_APPROVAL_TYPES, Approval

CONTENT_CHANGED = "This approval changed after it was shown. Read it again, then decide."
VERSION_REQUIRED = (
    "This request can only be decided from an up-to-date page. Reload the page, read the request again, then decide."
)


def _must_name_version(approval: Approval) -> bool:
    """Whether a decision on *approval* must say which version was read: it destroys something or runs an action.

    Any ``context.action`` counts, not only one found in the action registry, which holds what this process has
    imported so far. Every registered action is therefore covered whatever the import order, and so is a value
    that names none. A context that is not a mapping cannot be read, so it counts too.
    """
    if approval.approval_type in DESTRUCTIVE_APPROVAL_TYPES:
        return True
    context = approval.context
    if context is None:
        return False
    return not isinstance(context, dict) or context.get("action") is not None


def require_named_version(approval: Approval, version: str | None) -> None:
    """Refuse a decision that must say which version was read and does not."""
    if not version and _must_name_version(approval):
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"message": VERSION_REQUIRED})


def content_changed(current: BaseModel) -> HTTPException:
    """The refusal of an outdated version; it carries the approval as it is now, for the page to show."""
    approval = current.model_dump(mode="json")
    detail = {"message": CONTENT_CHANGED, "content_version": approval["content_version"], "approval": approval}
    return HTTPException(status.HTTP_409_CONFLICT, detail=detail)
