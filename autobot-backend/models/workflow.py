# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Workflow model — a durable, company-scoped identity for a workflow (#14210, #14271).

Sibling of ``models/workflow_permission.py`` (permissions *for* a workflow)
and ``models/workflow_audit.py`` (an audit trail *of* a workflow) — those two
existed with no ``workflows`` table behind them (#13939/#13963 audit).
Workflows themselves lived only in Redis (``api/workflow_state.py``,
crash-recoverable but with no relational identity and no company attribution)
or, for the legacy chat-triggered path, in a plain in-memory dict
(``api/workflow.py``'s ``active_workflows`` — erased on every process
restart). Neither carried a ``company_id``: a workflow did not know which
company it belonged to.

This is the FOUNDATION only (per owner direction on #14210): a real table
with a company-scoped identity that a future process node (#13963) can
reference and expect to still resolve tomorrow. It does not build process
nodes, canvas UI, or reconcile the Redis/in-memory stores onto this table —
that is the explicitly deferred "step 2" in #14210's proposed order.

``company_id`` is nullable at the schema level to hold legacy rows backfilled
from Redis by ``services/workflow_redis_backfill.py`` — those pre-existing
workflows carry no company attribution in their source data and cannot be
guessed at (see that module's docstring). Every NEW workflow created through
``llc.services.workflow.WorkflowService.create`` is required (at the service/
route layer, not the DB) to supply a ``company_id`` — a future process node
must only ever reference a company-attributed row.

#14271: the original schema made ``workflow_id`` the primary key — a
*globally* unique constraint — while every route and service above it treats
the identity as company-scoped (``WHERE company_id = ...`` on every read,
``assert_company_access`` on every route). That mismatch meant two companies
could never independently choose the same human-readable id, a same-company
duplicate raced an unhandled ``IntegrityError`` into a 500, and — worst —
the 201-vs-500 split on create was a cross-tenant presence oracle driven by a
field the caller controls. The identity is now a surrogate ``id`` (UUID)
primary key plus a ``UNIQUE (company_id, workflow_id)`` constraint, so the
constraint matches the scoping claim: two companies CAN share a
``workflow_id`` string, and only a true same-company duplicate conflicts.

No FK to an ``organizations`` table — mirrors ``LLCContact`` /
``LLCCompanyMembership`` / ``LLCSecret`` (see ``llc/models/contact.py``
docstring): companies inside one AutoBot installation are organisational
units of a single installation, not a foreign-keyed tenant boundary.
"""

import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func
from sqlalchemy.types import Uuid

from models.workflow_status import WorkflowStatus  # noqa: F401
from user_management.models.base import Base

# Provenance of a row — lets a reconciliation pass (and any report run
# against this table) tell a workflow created through the new company-scoped
# API apart from one recovered from a pre-existing, unattributed store.
SOURCE_CREATED = "created"
SOURCE_LEGACY_REDIS = "legacy_redis_unattributed"


class Workflow(Base):
    """A workflow's durable, (optionally company-scoped) identity.

    ``id`` is the surrogate primary key (#14271) — ``workflow_id`` stays the
    externally-visible identifier (matching the id shape every existing
    producer already uses: ``str(uuid.uuid4())`` in ``api/workflow.py``'s
    ``_execute_complex_workflow``, and the same in the ``WorkflowStateMachine``
    that ``api/workflow_state.py`` held until #23002, so a backfilled row keeps its
    original identity rather than being reminted under a new one) but is only unique *within*
    ``company_id`` (``uq_workflows_company_workflow`` below) — never globally.

    ``definition`` holds the workflow's descriptive payload (goal/steps/
    classification/etc.) as an opaque JSON blob — this table's job is to give
    a workflow a durable, queryable, company-scoped identity, not to
    normalize every field of every workflow shape the platform has produced
    over time (Redis ``WorkflowState``, the legacy in-memory dict, and future
    company-scoped creates all differ slightly).
    """

    __tablename__ = "workflows"
    __table_args__ = (
        UniqueConstraint("company_id", "workflow_id", name="uq_workflows_company_workflow"),
        # #18390: target of the composite (company_id, id) foreign keys of the Company OS
        # graph tables, so those rows can only reference a workflow of their own company.
        UniqueConstraint("company_id", "id", name="uq_workflows_company_id_id"),
        # #18390: a meta skill has no trigger and no owning role -- stated in the
        # schema, not only in the service, so no write path can produce one that has.
        CheckConstraint("kind IN ('workflow', 'meta_skill')", name="ck_workflows_kind"),
        CheckConstraint(
            "kind <> 'meta_skill' OR (owner_role_id IS NULL AND trigger_type IS NULL)",
            name="ck_workflows_meta_skill_unowned",
        ),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id = Column(String(255), nullable=False, index=True)
    company_id = Column(Uuid(as_uuid=True), nullable=True, index=True)
    name = Column(String(255), nullable=True)
    status = Column(String(50), nullable=False, default="planned")
    # created | legacy_redis_unattributed — see module constants above.
    source = Column(String(50), nullable=False, default=SOURCE_CREATED)
    definition = Column(JSONB, nullable=False, default=dict)
    created_by = Column(Uuid(as_uuid=True), nullable=True)
    # --- Company OS (#18390): the workflow layer of roles -> workflows -> processes.
    # ``workflow`` | ``meta_skill`` (llc.models.company_os_enums.WorkflowKind).
    kind = Column(String(20), nullable=False, default="workflow", server_default="workflow")
    # NULL on rows that predate Company OS and on every meta skill. The role is not
    # the holder: the next holder of the role inherits the workflow.
    owner_role_id = Column(Uuid(as_uuid=True), nullable=True, index=True)
    # One trigger per workflow (llc.models.company_os_enums.TriggerType); NULL = none.
    trigger_type = Column(String(32), nullable=True)
    trigger_config = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'"))
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def __repr__(self) -> str:
        return f"<Workflow workflow_id={self.workflow_id!r} company={self.company_id} status={self.status}>"


__all__ = ["Workflow", "SOURCE_CREATED", "SOURCE_LEGACY_REDIS"]
