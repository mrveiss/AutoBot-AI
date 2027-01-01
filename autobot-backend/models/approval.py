# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Approval Gate Models (#1402)

SQLAlchemy models for human-in-the-loop approval gates.
"""

import uuid
from enum import Enum

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Text, cast, func, literal_column, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.types import Uuid

from user_management.models.base import Base


class ApprovalStatus(str, Enum):
    """Possible statuses for an approval gate.

    Canonical for both the platform-general and the LLC company-scoped case
    (#17043): WITHDRAWN/EXPIRED were LLC-only until this merge.
    """

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVISION_REQUESTED = "revision_requested"
    WITHDRAWN = "withdrawn"
    EXPIRED = "expired"


class ApprovalType(str, Enum):
    """Categories of approval gates.

    Canonical for both the platform-general and the LLC company-scoped case
    (#17043): HIRE..FINDING_PROMOTION were LLC-only (``llc/models/enums.py``)
    until this merge -- ``llc.models.enums.ApprovalType`` now re-exports this
    class rather than defining its own, so the two never drift apart again.
    """

    DESTRUCTIVE_ACTION = "destructive_action"
    RESOURCE_REQUEST = "resource_request"
    CREATE_AGENT = "create_agent"
    WORKFLOW_GATE = "workflow_gate"
    HIRE = "hire"
    STRATEGY = "strategy"
    BUDGET_OVERRIDE = "budget_override"
    SPRINT_CLOSE = "sprint_close"
    PROJECT_DISPOSAL = "project_disposal"
    FINDING_PROMOTION = "finding_promotion"


class ApprovalSource(str, Enum):
    """Which surface raised an approval (#13421).

    The seven pre-existing approval surfaces plus the MCP tool-schema gate (#13414).
    ``terminal_command`` covers both the chat command card and the command permission
    dialog -- they share one backend. Stored in ``Approval.source`` (nullable: rows
    created before #13421, and the LLC company case, carry none).
    """

    TERMINAL_COMMAND = "terminal_command"
    AGENT_TOOL = "agent_tool"
    WORKFLOW_PLAN = "workflow_plan"
    PLUGIN_CAPABILITY = "plugin_capability"
    AUTORESEARCH = "autoresearch"
    SKILL_GOVERNANCE = "skill_governance"
    COMPANY = "company"
    MCP_TOOL_SCHEMA = "mcp_tool_schema"
    WORKFLOW_STEP = "workflow_step"  # a step of an automated workflow waiting for its owner (#20917)


class Approval(Base):
    """A human-in-the-loop approval gate request (#1402)."""

    __tablename__ = "approvals"
    __table_args__ = (Index("ix_approvals_company_status", "company_id", "status"),)

    id = Column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    approval_type = Column(
        String(50),
        nullable=False,
        index=True,
    )
    status = Column(
        String(30),
        nullable=False,
        default=ApprovalStatus.PENDING.value,
        index=True,
    )
    # NULL = platform-general (unscoped); set = an LLC company-scoped approval
    # (#17043). No FK: matches the pre-merge llc_approvals.company_id, which
    # was never FK-constrained either.
    company_id = Column(
        Uuid(as_uuid=True),
        nullable=True,
        index=True,
    )
    # A caller-supplied identifier: a plain string for a platform-general
    # requester, or an LLC agent's UUID stringified (#17043 merge -- LLC's
    # requested_by_agent_id column becomes this column's value, not a second
    # typed column, since this one already had no type constraint to violate).
    requested_by_agent = Column(
        String(255),
        nullable=True,
        index=True,
    )
    decided_by_user = Column(String(255), nullable=True)
    workflow_id = Column(
        String(255),
        nullable=True,
        index=True,
    )
    workflow_step = Column(String(255), nullable=True)
    context = Column(JSONB, nullable=True, default=dict)
    # timezone=True (#17072 CI): the unified table now also receives
    # llc_approvals' tz-aware decided_at values (migration 20260918_094).
    decided_at = Column(DateTime(timezone=True), nullable=True)
    # One-approval-record columns (#13421 S1). All nullable: rows that predate the
    # migration (and the LLC case) keep NULL and are never rewritten.
    source = Column(String(50), nullable=True, index=True)  # ApprovalSource value
    risk_tier = Column(String(20), nullable=True, index=True)  # autobot_shared.risk_tier.RiskTier value
    expires_at = Column(DateTime(timezone=True), nullable=True)
    payload_hash = Column(String(64), nullable=True)  # sha256 hex of the proposed payload
    resume_ref = Column(String(255), nullable=True)  # key the source's resume handler continues from
    # Username (session ``metadata.owner``, never a user id) of the person whose session raised a
    # sourced approval; the pending list shows it to that user only (#18413, THREAT_MODEL s2).
    owner_user = Column(String(255), nullable=True, index=True)

    # Relationships
    comments = relationship(
        "ApprovalComment",
        back_populates="approval",
        cascade="all, delete-orphan",
        # One transaction stamps one time: the system note then comes before the decider's comment (#17043).
        order_by="[ApprovalComment.created_at, ApprovalComment.author_type != 'system', ApprovalComment.id]",
    )
    task_links = relationship(
        "TaskApprovalLink",
        back_populates="approval",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Approval id={self.id} " f"type={self.approval_type} " f"status={self.status}>"


class ApprovalComment(Base):
    """A comment on an approval gate (#1402)."""

    __tablename__ = "approval_comments"

    id = Column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    approval_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("approvals.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author = Column(String(255), nullable=False)
    author_type = Column(
        String(20),
        nullable=False,
        default="human",
    )
    body = Column(Text, nullable=False)

    # Relationships
    approval = relationship(
        "Approval",
        back_populates="comments",
    )

    def __repr__(self) -> str:
        return f"<ApprovalComment id={self.id} " f"author={self.author}>"


class TaskApprovalLink(Base):
    """Links a task/issue to an approval gate (#1402)."""

    __tablename__ = "task_approval_links"

    id = Column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    approval_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("approvals.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    task_id = Column(
        String(255),
        nullable=False,
        index=True,
    )
    task_type = Column(
        String(50),
        nullable=False,
        default="github_issue",
    )

    # Relationships
    approval = relationship(
        "Approval",
        back_populates="task_links",
    )

    def __repr__(self) -> str:
        return f"<TaskApprovalLink " f"task={self.task_id} " f"approval={self.approval_id}>"


#: One PENDING conversation-file-cleanup proposal per file, enforced by the database (#20234).
#: Two workers (a delete and a startup sweep) can both pass an application-level "already proposed"
#: read; only a unique index makes the second insert fail. Partial, so it constrains nothing else in
#: this table and never an approved, rejected or expired row. PostgreSQL only -- ``ddl_if`` keeps
#: SQLite test stores, which lack the partial-index predicate on a JSON expression, unaffected.
PENDING_FILE_CLEANUP_INDEX = "uq_approvals_pending_file_cleanup"
PENDING_FILE_CLEANUP_WHERE = (
    "status = 'pending' AND requested_by_agent = 'conversation-file-cleanup' "
    "AND context ->> 'action' = 'conversation_file_cleanup'"
)
Index(
    PENDING_FILE_CLEANUP_INDEX,
    Approval.context["file_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_FILE_CLEANUP_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING run-record cleanup proposal per deleted code source, enforced by the database (#21417).
#: Two deletes can both pass the "already proposed" read. PostgreSQL only, like the file-cleanup index above.
PENDING_SOURCE_RUN_RECORD_INDEX = "uq_approvals_pending_source_run_record_cleanup"
PENDING_SOURCE_RUN_RECORD_WHERE = "status = 'pending' AND context ->> 'action' = 'source_run_record_cleanup'"
Index(
    PENDING_SOURCE_RUN_RECORD_INDEX,
    Approval.context["source_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_SOURCE_RUN_RECORD_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING request to remove leftover transcriber audio (#23906): every worker proposes at startup, and only a
#: unique index makes the second insert fail. PostgreSQL only, like the file-cleanup index above.
PENDING_LEFTOVER_AUDIO_INDEX = "uq_approvals_pending_transcriber_leftover_audio"
PENDING_LEFTOVER_AUDIO_WHERE = "status = 'pending' AND context ->> 'action' = 'transcriber_leftover_audio_remove'"
Index(
    PENDING_LEFTOVER_AUDIO_INDEX,
    Approval.context["action"].astext,
    unique=True,
    postgresql_where=text(PENDING_LEFTOVER_AUDIO_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING knowledge-base cleanup proposal per target, enforced by the database (#20992): the connector
#: credential strip (per connector) and the empty-collection delete (per collection). The proposers read for an
#: open proposal and then create one; only a unique index makes the second concurrent insert fail.
PENDING_CONNECTOR_CREDENTIAL_INDEX = "uq_approvals_pending_connector_credential_strip"
PENDING_CONNECTOR_CREDENTIAL_WHERE = "status = 'pending' AND context ->> 'action' = 'connector_credential_strip'"
Index(
    PENDING_CONNECTOR_CREDENTIAL_INDEX,
    Approval.context["connector_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_CONNECTOR_CREDENTIAL_WHERE),
).ddl_if(dialect="postgresql")

PENDING_EMPTY_COLLECTION_INDEX = "uq_approvals_pending_empty_collection_delete"
PENDING_EMPTY_COLLECTION_WHERE = "status = 'pending' AND context ->> 'action' = 'chroma_empty_collection_delete'"
Index(
    PENDING_EMPTY_COLLECTION_INDEX,
    Approval.context["collection"].astext,
    unique=True,
    postgresql_where=text(PENDING_EMPTY_COLLECTION_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING workflow-grant subject remap proposal per scope, enforced by the database (#22180). The proposal
#: covers the whole grant table, so two concurrent admin requests can both pass the application-level "already
#: proposed" read; only a unique index makes the second insert fail. PostgreSQL only, like the indexes above.
PENDING_GRANT_REMAP_INDEX = "uq_approvals_pending_workflow_grant_remap"
PENDING_GRANT_REMAP_WHERE = "status = 'pending' AND context ->> 'action' = 'workflow_grant_subject_remap'"
Index(
    PENDING_GRANT_REMAP_INDEX,
    Approval.context["scope"].astext,
    unique=True,
    postgresql_where=text(PENDING_GRANT_REMAP_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING owner proposal per chat session, enforced by the database (#20030). Two admins' requests
#: can both pass the application-level "already pending" read; only a unique index makes the second
#: insert fail, and the route answers it 409. Partial, so it constrains nothing but pending rows of
#: this one action. PostgreSQL only, like the file-cleanup index above.
PENDING_SESSION_OWNER_INDEX = "uq_approvals_pending_chat_session_owner"
PENDING_SESSION_OWNER_WHERE = "status = 'pending' AND context ->> 'action' = 'chat_session_owner_assign'"
Index(
    PENDING_SESSION_OWNER_INDEX,
    Approval.context["session_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_SESSION_OWNER_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING SSH-password deletion proposal per node, enforced by the database (#20046). The SLM can retry
#: while an earlier proposal is still pending, and two requests can both pass the application-level read;
#: only a unique index makes the second insert fail, and the route then returns the existing proposal.
PENDING_SSH_CREDENTIAL_INDEX = "uq_approvals_pending_ssh_password_deletion"  # pragma: allowlist secret
PENDING_SSH_CREDENTIAL_WHERE = (
    "status = 'pending' AND context ->> 'action' = 'slm_node_ssh_password_delete'"  # pragma: allowlist secret
)
Index(
    PENDING_SSH_CREDENTIAL_INDEX,
    Approval.context["node_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_SSH_CREDENTIAL_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING internal-key realign proposal per node, enforced by the database (#20750): the same race as
#: above, on the updater's propose call. The route returns the winner's proposal.
PENDING_KEY_REALIGN_INDEX = "uq_approvals_pending_key_realign"
PENDING_KEY_REALIGN_WHERE = "status = 'pending' AND context ->> 'action' = 'slm_backend_internal_key_realign'"
Index(
    PENDING_KEY_REALIGN_INDEX,
    Approval.context["node_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_KEY_REALIGN_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING ``.env.*~`` cleanup proposal per node, enforced by the database (#20567). Keyed by the node as
#: well as the action, so a request made on one installation never blocks another's when they share a store.
PENDING_ENV_COPIES_INDEX = "uq_approvals_pending_env_copies_cleanup"
PENDING_ENV_COPIES_WHERE = "status = 'pending' AND context ->> 'action' = 'env_backup_copies_cleanup'"
Index(
    PENDING_ENV_COPIES_INDEX,
    Approval.context["action"].astext,
    Approval.context["node"].astext,
    unique=True,
    postgresql_where=text(PENDING_ENV_COPIES_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING stale code-sync file cleanup proposal per old sync location per node, enforced by the database
#: (#22033): the SLM's propose call can be retried or raced, and only a unique index makes the second insert fail.
PENDING_STALE_SYNC_FILES_INDEX = "uq_approvals_pending_stale_sync_files_cleanup"
PENDING_STALE_SYNC_FILES_WHERE = "status = 'pending' AND context ->> 'action' = 'slm_node_stale_sync_files_cleanup'"
Index(
    PENDING_STALE_SYNC_FILES_INDEX,
    Approval.context["location"].astext,
    unique=True,
    postgresql_where=text(PENDING_STALE_SYNC_FILES_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING unscoped code-graph cleanup proposal per graph collection, enforced by the database (#21010):
#: the propose route reads for an open proposal and then creates one, so two requests can both create.
PENDING_CODE_GRAPH_UNSCOPED_INDEX = "uq_approvals_pending_code_graph_unscoped_delete"
PENDING_CODE_GRAPH_UNSCOPED_WHERE = "status = 'pending' AND context ->> 'action' = 'code_graph_unscoped_delete'"
Index(
    PENDING_CODE_GRAPH_UNSCOPED_INDEX,
    Approval.context["collection"].astext,
    unique=True,
    postgresql_where=text(PENDING_CODE_GRAPH_UNSCOPED_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING sync-removal proposal per kind, project root and fact batch, enforced by the database (#20028): the
#: sync proposes on every run and two runs can both pass the "already proposed" read.
PENDING_KB_SYNC_REMOVAL_INDEX = "uq_approvals_pending_kb_sync_removal"
PENDING_KB_SYNC_REMOVAL_WHERE = "status = 'pending' AND context ->> 'action' = 'kb_sync_removal'"
Index(
    PENDING_KB_SYNC_REMOVAL_INDEX,
    Approval.context["scope"].astext,
    unique=True,
    postgresql_where=text(PENDING_KB_SYNC_REMOVAL_WHERE),
).ddl_if(dialect="postgresql")


#: One PENDING request to remove stored copies of environment-supplied secrets (#23716), and one to re-seal
#: field-sealed values (#20744): each covers everything it is about, so its ``scope`` marker has one value.
#: Full predicates, for a new database. An upgraded one that already held duplicates carries a ``created_at`` cutoff
#: as well (``migrations.pending_unique``).
PENDING_ENV_SECRET_COPY_INDEX = (
    "uq_approvals_pending_env_secret_copy_removal"  # nosec B105  # pragma: allowlist secret -- an index name
)
PENDING_ENV_SECRET_COPY_WHERE = (
    "status = 'pending' AND context ->> 'action' = "
    "'env_secret_copy_removal'"  # nosec B105  # pragma: allowlist secret -- an index predicate
)
Index(
    PENDING_ENV_SECRET_COPY_INDEX,
    Approval.context["scope"].astext,
    unique=True,
    postgresql_where=text(PENDING_ENV_SECRET_COPY_WHERE),
).ddl_if(dialect="postgresql")

PENDING_FIELD_RESEAL_INDEX = "uq_approvals_pending_field_seal_reseal"
PENDING_FIELD_RESEAL_WHERE = "status = 'pending' AND context ->> 'action' = 'field_seal_reseal'"
Index(
    PENDING_FIELD_RESEAL_INDEX,
    Approval.context["scope"].astext,
    unique=True,
    postgresql_where=text(PENDING_FIELD_RESEAL_WHERE),
).ddl_if(dialect="postgresql")

#: One PENDING request to store the older MCP client tokens as a digest (#22818); it covers all of them.
PENDING_MCP_TOKENS_REKEY_INDEX = "uq_approvals_pending_mcp_tokens_rekey"
PENDING_MCP_TOKENS_REKEY_WHERE = "status = 'pending' AND context ->> 'action' = 'mcp_tokens_rekey'"
Index(
    PENDING_MCP_TOKENS_REKEY_INDEX,
    Approval.context["scope"].astext,
    unique=True,
    postgresql_where=text(PENDING_MCP_TOKENS_REKEY_WHERE),
).ddl_if(dialect="postgresql")

#: One PENDING request to copy the legacy stored credentials into the vault (#22646); it covers all of them.
PENDING_CONNECTOR_VAULT_IMPORT_INDEX = "uq_approvals_pending_connector_vault_import"
PENDING_CONNECTOR_VAULT_IMPORT_WHERE = "status = 'pending' AND context ->> 'action' = 'connector_vault_import'"
Index(
    PENDING_CONNECTOR_VAULT_IMPORT_INDEX,
    Approval.context["scope"].astext,
    unique=True,
    postgresql_where=text(PENDING_CONNECTOR_VAULT_IMPORT_WHERE),
).ddl_if(dialect="postgresql")

#: One PENDING SLM secret migration per key set (#22655): ``node_id`` is the digest of the key names it covers.
PENDING_SLM_SECRET_MIGRATE_INDEX = (
    "uq_approvals_pending_slm_secret_vault_migrate"  # nosec B105  # pragma: allowlist secret -- an index name
)
PENDING_SLM_SECRET_MIGRATE_WHERE = (
    "status = 'pending' AND context ->> 'action' = "
    "'slm_secret_vault_migrate'"  # nosec B105  # pragma: allowlist secret -- an index predicate
)
Index(
    PENDING_SLM_SECRET_MIGRATE_INDEX,
    Approval.context["node_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_SLM_SECRET_MIGRATE_WHERE),
).ddl_if(dialect="postgresql")

#: One PENDING removal of remote secret copies per key set (#22655), keyed like the migration above.
PENDING_SLM_REMOTE_COPY_INDEX = (
    "uq_approvals_pending_slm_secret_remote_copy_remove"  # nosec B105  # pragma: allowlist secret -- an index name
)
PENDING_SLM_REMOTE_COPY_WHERE = (
    "status = 'pending' AND context ->> 'action' = "
    "'slm_secret_remote_copy_remove'"  # nosec B105  # pragma: allowlist secret -- an index predicate
)
Index(
    PENDING_SLM_REMOTE_COPY_INDEX,
    Approval.context["node_id"].astext,
    unique=True,
    postgresql_where=text(PENDING_SLM_REMOTE_COPY_WHERE),
).ddl_if(dialect="postgresql")

#: One PENDING request per subject for the kinds below (#23552, #23059): each proposer reads for an open one and then
#: creates, so two requests can both create. ``index name: (predicate, key expressions)``.
PENDING_SUBJECT_INDEXES = {
    name: (f"status = 'pending' AND context ->> '{field}' = '{value}'", keys)
    for name, field, value, keys in (
        (
            "uq_approvals_pending_provider_key_env_migration",
            "action",
            "provider_key_env_migration",
            (Approval.context["scope"].astext,),
        ),
        (
            "uq_approvals_pending_legacy_transcript_delete",
            "action",
            "legacy_transcript_delete",
            (Approval.context["session_id"].astext,),
        ),
        (
            "uq_approvals_pending_collection_space_stamp",
            "action",
            "stamp_collection_embedding_space",
            (Approval.context["collection"].astext,),
        ),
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
        (
            "uq_approvals_pending_code_index_legacy_removal",
            "action",
            "code_index_legacy_removal",
            (Approval.context["collection"].astext,),
        ),
    )
}
for _name, (_where, _keys) in PENDING_SUBJECT_INDEXES.items():
    Index(_name, *_keys, unique=True, postgresql_where=text(_where)).ddl_if(dialect="postgresql")
