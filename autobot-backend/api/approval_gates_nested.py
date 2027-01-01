# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The comments and task links nested in an approval response (``api/approval_gates.py``)."""

from typing import List

from api.schemas_approvals import ApprovalCommentResponse, TaskApprovalLinkResponse


def build_comments(approval) -> List[ApprovalCommentResponse]:
    """Build comment responses from approval ORM object (#1402)."""
    comments = []
    for c in getattr(approval, "comments", []) or []:
        comments.append(
            ApprovalCommentResponse(
                id=str(c.id),
                approval_id=str(c.approval_id),
                author=c.author,
                author_type=c.author_type,
                body=c.body,
                created_at=(c.created_at.isoformat() if c.created_at else None),
            )
        )
    return comments


def build_task_links(approval) -> List[TaskApprovalLinkResponse]:
    """Build task link responses from approval ORM object (#1402)."""
    task_links = []
    for tl in getattr(approval, "task_links", []) or []:
        task_links.append(
            TaskApprovalLinkResponse(
                id=str(tl.id),
                approval_id=str(tl.approval_id),
                task_id=tl.task_id,
                task_type=tl.task_type,
            )
        )
    return task_links
