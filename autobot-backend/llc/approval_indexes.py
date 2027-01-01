# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Company OS's "one pending proposal per subject" indexes on the base ``approvals`` table (#23552).

``llc.models`` imports this, so whatever compares the metadata with the migrations sees them. It maps no table:
code that may not register Company OS's tables can import it alone.
"""

from sqlalchemy import Text, cast, func, literal_column

from models.approval import Approval, declare_pending_subjects

SUBJECTS = (
    (
        "uq_approvals_pending_project_backfill",
        "action",
        "llc.project_backfill",
        (Approval.context["company_id"].astext,),
    ),
    (
        "uq_approvals_pending_ai_line_change",
        "action",
        "ai_line.set_line",
        (
            Approval.context["scope_id"].astext,
            Approval.context["action_key"].astext,
            Approval.context["line"].astext,
            # a plan's request is the plan's, whoever retries it; without a plan it is the requester's
            func.coalesce(Approval.context["plan_ref"].astext, Approval.requested_by_agent),
        ),
    ),
    (
        "uq_approvals_pending_code_source_removal_retry",
        "action",
        "llc.code_source_removal_retry",
        (func.coalesce(cast(Approval.company_id, Text), literal_column("''")),),  # a group may have no company
    ),
    (
        "uq_approvals_pending_attachment_orphan_files",
        "kind",
        "attachment_orphan_files",
        # the sweep reads only its own requests, so another requester's row never blocks it
        (Approval.context["kind"].astext, Approval.requested_by_agent),
    ),
)

declare_pending_subjects(*SUBJECTS)
