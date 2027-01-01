# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
WorkflowAuditLog Model (#2152)

Audit trail for all workflow lifecycle actions:
create, edit, run, approve, delete, view, grant, revoke.

Written once by convention. The database does not enforce it and the rows are not hash-chained
(the chain covers ``audit_logs``; this table joins it when it is recorded through the canonical
service, #18284).
"""

import uuid

from sqlalchemy import Column, DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func
from sqlalchemy.types import Uuid

from user_management.models.base import Base


class WorkflowAuditLog(Base):
    """
    Audit log entry for a workflow action (#2152).

    Read only: the rows written before workflow events moved to ``audit_logs`` (#18284).
    Nothing writes this table any more; moving its rows is a #17038 proposal, not code.
    """

    __tablename__ = "workflow_audit_log"

    id = Column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    timestamp = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )
    user_id = Column(String(255), nullable=False, index=True)
    workflow_id = Column(String(255), nullable=False, index=True)
    # create | edit | run | approve | delete | view | grant | revoke
    action = Column(String(50), nullable=False, index=True)
    details = Column(JSONB, nullable=True)

    def __repr__(self) -> str:
        return f"<WorkflowAuditLog workflow={self.workflow_id} " f"user={self.user_id} action={self.action}>"
