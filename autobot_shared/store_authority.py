# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which store is authoritative for each persisted concept (#15663).

AutoBot keeps the same datum in Redis, Postgres and ChromaDB, and until this
table existed nothing said which copy wins when they disagree. That is not a
theoretical race: #12733 watched ``facts/by_category`` go 43 -> 0 while 22
ChromaDB vectors survived, because Redis was the only durable home a fact had
and no rule said it shouldn't be.

Three rules, and this module is where they are stated:

1. **Every persisted concept names its system of record.** One store is durable
   and authoritative; :attr:`Concept.system_of_record` is that store.
2. **Every other copy is a rebuildable projection.** If a copy cannot be
   reconstructed from the system of record it is not a cache, it is a second
   original -- which is the defect. :attr:`Concept.rebuilt_by` names the code
   that does the reconstructing, so the claim is checkable rather than asserted.
3. **Derived status is computed, never stored beside the data.** A flag written
   next to a datum to describe another store's contents drifts the moment the
   two disagree; ask the other store instead.

The table lives in code rather than in ``docs/`` so it is reachable *from the
copy site*: a module that persists a concept calls :func:`system_of_record` at
import time, which fails loudly on a name this table does not know.
``repo_tests/store_authority_test.py`` holds the other direction -- a module
that durably writes to two stores without a declaration is a finding.

A Redis system of record is legal, and some of the entries below are exactly
that. What is not legal is an *unstated* one: :attr:`Concept.note` must say why
the datum is genuinely ephemeral, and the guard enforces that it is non-empty.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Tuple


class Store(str, Enum):
    """A place bytes can outlive the process that wrote them."""

    POSTGRES = "postgres"
    REDIS = "redis"
    CHROMADB = "chromadb"
    DISK = "disk"
    #: Process memory that outlives the request but not the process (#17450).
    #: NOT a place bytes survive, and named here precisely so a concept kept
    #: this way can be DECLARED and seen to be inadequate. Before this member
    #: existed the MCP pre-auth lockout could not be written down at all: it is
    #: not one of the durable stores, so `stores_written()` correctly reported
    #: nothing, every entry was correct and every audit passed. An absence
    #: nobody could have corrected is a gap in the type, not in the table.
    #:
    #: A concept declared PROCESS is a finding, not a resting state.
    PROCESS = "process"


@dataclass(frozen=True)
class Concept:
    """One persisted concept, its authoritative store, and its copies."""

    name: str
    system_of_record: Store
    #: Every other store holding the same datum. Each must be rebuildable.
    projections: Tuple[Store, ...]
    #: Repo-relative modules that write this concept to any of its stores.
    write_sites: Tuple[str, ...]
    #: How a projection is reconstructed from the system of record -- a symbol,
    #: a command, or the sentence that makes the rebuild obvious. Rule 2 is only
    #: worth stating if the reconstruction actually exists.
    rebuilt_by: str
    #: Why this authority, and -- when the system of record is Redis -- why the
    #: datum is genuinely ephemeral. Required for a Redis system of record.
    note: str = ""


_FACTS = "autobot-backend/knowledge/facts.py"


def legacy_conversation_transcripts_dir() -> Path:
    """The ONE resolution of the legacy transcript directory, absolute (#18293).

    Read from SSOT config: ``config.path.legacy_transcripts_dir``
    (``AUTOBOT_LEGACY_TRANSCRIPTS_DIR``), relative to ``base_dir`` unless absolute.
    The default, ``data/conversation_transcripts`` under ``base_dir``, is where the
    retired writer put the files: it resolved that path against its working
    directory, and on an Ansible install ``AUTOBOT_BASE_DIR`` IS the backend's code
    and working directory. It is not ``data_dir``/``PATH.DATA_DIR``, where readers
    used to look and nothing was ever written. No working-directory dependence: a
    script run from anywhere resolves the same directory as the service.
    ``repo_tests/conversation_turn_single_store_18293_test.py`` fails a write under it.
    """
    from autobot_shared.ssot_config import config

    return config.path.resolve(config.path.legacy_transcripts_dir).resolve()


#: Keyed by concept name. Ordered by store so a reader can see, in one pass,
#: which concepts share an authority.
STORE_AUTHORITY: dict[str, Concept] = {
    "knowledge_facts": Concept(
        name="knowledge_facts",
        system_of_record=Store.POSTGRES,
        projections=(Store.REDIS, Store.CHROMADB),
        write_sites=(
            _FACTS,
            "autobot-backend/knowledge/fact_store.py",
            # #17545: writes the source-liveness observation columns only --
            # never content, and never `source_gone_at`, which is an event.
            "autobot-backend/knowledge/source_liveness.py",
            "autobot-backend/knowledge/fact_projection.py",
            "autobot-backend/knowledge/ownership.py",
            "autobot-backend/api/knowledge_vectorization.py",
            "autobot-backend/background_vectorization.py",
        ),
        rebuilt_by="FactsMixin.rebuild_fact_projections() replays knowledge_facts rows into the "
        "fact:* hashes and their indexes; the ChromaDB vectors are rebuilt by re-embedding "
        "the row content (background_vectorization reconciles what is missing). The other direction, "
        "adopt_legacy_facts() at every start, writes the row of a fact found only on Redis.",
        note="Redis with RDB snapshots was the only durable home a fact had, and #12733 lost 43 of "
        "them. The row is the fact; the hash is a read cache and the vector is an index. The "
        "content_hash:<h> dedup index (and the content_hash column) is derived from "
        "autobot_shared.content_digest.fact_dedup_key alone (#15722): a projection rebuilt from a "
        "differently-computed key is not the same projection.",
    ),
    "identity_and_rbac": Concept(
        name="identity_and_rbac",
        system_of_record=Store.POSTGRES,
        projections=(Store.REDIS,),
        write_sites=(
            "autobot_shared/user_management/middleware/rbac_middleware.py",
            "autobot-slm-backend/user_management/services/sso_service.py",
        ),
        rebuilt_by="Every Redis entry is written with setex and re-derived from the users/roles/"
        "permissions tables on the next miss; the invalidation pubsub drops them early.",
    ),
    "llc_work": Concept(
        name="llc_work",
        system_of_record=Store.POSTGRES,
        projections=(Store.REDIS, Store.CHROMADB),
        write_sites=(
            "autobot-backend/llc/services/portability.py",
            "autobot-backend/llc/services/work_item_service.py",
            "autobot-backend/llc/services/handoff.py",
            "autobot-backend/llc/services/goal.py",
            "autobot-backend/llc/scheduler/heartbeat_scheduler.py",
            "autobot-backend/llc/scheduler/session_checkpointer.py",
        ),
        rebuilt_by="SessionCheckpointer re-adds due agents to the heartbeat sorted set from the "
        "run rows; the checkout keys are NX locks with a TTL and the H2A brief is a TTL cache. "
        "GoalService.upsert re-embeds a goal row, so the collection is rebuildable from Postgres.",
    ),
    "company_os_model": Concept(
        name="company_os_model",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=(
            "autobot-backend/llc/services/company_os/processes.py",
            "autobot-backend/llc/services/company_os/workflows.py",
            "autobot-backend/llc/services/company_os/graphs.py",
            "autobot-backend/llc/services/company_os/role_skills.py",
            "autobot-backend/llc/services/company_os/plans.py",
            "autobot-backend/llc/services/company_os/plan_store.py",
            "autobot-backend/llc/services/budget.py",
        ),
        rebuilt_by="Postgres is the only copy: roles -> workflows -> processes live in the workflows "
        "table (the existing Automation store, extended with kind, owner role and trigger) and the "
        "llc_processes, llc_workflow_nodes, llc_workflow_transitions and llc_role_skills tables; "
        "a Workflow Planner plan is one JSONB document per revision in company_os_workflow_plans; "
        "each LLM call an agent reports is one company_os_cost_events row tied to its work item. "
        "There is no projection to rebuild (#18390, #19934, #16016).",
    ),
    "device_credentials": Concept(
        name="device_credentials",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=("autobot-backend/api/mobile_devices.py",),
        rebuilt_by="desktop_mobile_devices rows are the credential; nothing else stores one.",
    ),
    "session_collaboration": Concept(
        name="session_collaboration",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=("autobot-backend/api/collaboration.py",),
        rebuilt_by="session_collaborations rows (owner/collaborators/invitations) are the "
        "record; nothing else stores a copy. #16464 ported the table into the canonical "
        "Alembic chain -- it existed only in an orphaned, never-applied migration before.",
    ),
    "collaboration_event_history": Concept(
        name="collaboration_event_history",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=(
            "autobot-backend/api/collaboration.py",
            "autobot-backend/websocket/presence.py",
        ),
        rebuilt_by="collaboration_events rows are the record; nothing else stores a copy. "
        "The live broadcast relay (websocket/presence.py) and the REST share-secret "
        "endpoint both persist here in addition to broadcasting, so a client that "
        "reconnects sees the same events it would have seen live (#16460).",
    ),
    "activity_audit_trail": Concept(
        name="activity_audit_trail",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=(
            "autobot-backend/utils/activity_tracker.py",
            "autobot-backend/integrations/desktop_tracking.py",
        ),
        rebuilt_by="terminal_activities/file_activities/browser_activities/"
        "desktop_activities/secret_usage rows are the audit record; nothing else stores a "
        "copy. #16464 ported all five tables into the canonical Alembic chain -- same "
        "orphaned-migration gap as session_collaboration, above. #16466 retired the "
        "terminal/file/browser/secret-usage writer code as dead (zero callers anywhere; "
        "#873's own acceptance checklist for those three was never completed, and nothing "
        "reads them either) -- only desktop_activities receives real rows today. The other "
        "four tables stay, empty, for the cascade-delete-safety reason #16464 fixed, "
        "independent of whether anything writes to them.",
    ),
    "audit_trail": Concept(
        name="audit_trail",
        system_of_record=Store.POSTGRES,
        projections=(Store.REDIS,),
        write_sites=(
            "autobot-backend/services/audit/store.py",
            "autobot-backend/services/audit/projection.py",
            "autobot_shared/user_management/audit_rows.py",
        ),
        rebuilt_by="services.audit.audit.rebuild_projection() replays audit_logs rows into the "
        "audit:unified and audit:category:* sorted sets; nothing reads those keys as an answer.",
        note="#17225 D1: the owner chose to extend the existing audit_logs table rather than add "
        "a second Postgres audit table. Every audit_logs row is built by audit_rows.audit_row, "
        "whether the canonical service or a shared RBAC/org/team writer records it. #17219: every "
        "new row is sealed into a hash chain with a keyed MAC by the before_insert listener in "
        "autobot_shared/audit_chain_writer.py, so the ORM insert is the only write path; a core or raw "
        "insert leaves an unchained row that services/audit/integrity.py reports.",
    ),
    "verbatim_memory": Concept(
        name="verbatim_memory",
        system_of_record=Store.CHROMADB,
        projections=(Store.REDIS,),
        write_sites=(
            "autobot-backend/memory/verbatim_store.py",
            "autobot-backend/api/memory_privacy.py",
        ),
        rebuilt_by="VerbatimStore._index_symbolic re-tokenises a chunk into the inverted term "
        "index, so the Redis sets are reconstructible from the autobot_verbatim collection.",
        note="The chunks are on disk in ChromaDB and the collection is append-only; the Redis "
        "term index exists only to make exact-word search fast.",
    ),
    "code_index": Concept(
        name="code_index",
        system_of_record=Store.DISK,
        projections=(Store.CHROMADB,),
        write_sites=("autobot-backend/services/knowledge/code_indexer.py",),
        rebuilt_by="CodeIndexer.index_directory(root_dir, force=True) re-extracts and re-embeds the source tree; "
        "force also skips the per-file hash cache, which is itself derived from those files.",
        note="The repository source files are the record; the code-graph collection is derived from them "
        "(owner decision 2026-12-23, #23514). Pruning records a re-index no longer produces is projection "
        "maintenance and needs no #17038 approval.",
    ),
    "codebase_analytics": Concept(
        name="codebase_analytics",
        system_of_record=Store.CHROMADB,
        projections=(),
        write_sites=(
            "autobot-backend/api/codebase_analytics/chromadb_storage.py",
            # #21003: the per-source run record (type run_status), under `owner_source`
            # so the per-source delete in chromadb_storage leaves it alone.
            "autobot-backend/api/codebase_analytics/run_status.py",
            # #24434: run records and live pointers (autobot_code_runs), and the switch between generations.
            "autobot-backend/knowledge/code_generations.py",
            "autobot-backend/api/codebase_analytics/collection_retirement.py",
        ),
        rebuilt_by="Every findings row is derived from the repository by re-running the analysis. "
        "The run record is not: it is the only account of how a run ended and when the last "
        "complete one finished, and a re-run writes a new account rather than rebuilding the old.",
    ),
    "multimodal_vectors": Concept(
        name="multimodal_vectors",
        system_of_record=Store.CHROMADB,
        projections=(Store.REDIS,),
        write_sites=("autobot-backend/npu_semantic_search.py",),
        rebuilt_by="The Redis entries are embeddings cached under a TTL and are regenerated by "
        "the NPU on the next miss.",
    ),
    "session_shares": Concept(
        name="session_shares",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=("autobot-backend/security/session_shares.py",),
        rebuilt_by="No projections: access is decided from the chat_session_shares table. The legacy Redis keys "
        "session:shared_with:* and user:shared_sessions:* are not a projection; adopt_redis_shares copies "
        "pre-#18890 Redis-only shares into the table once ever, recorded in the durable "
        "chat_session_share_adoption row (#18890).",
        note="Who a chat is shared with. A share lasts until the owner unshares it; it was a 30-day Redis "
        "set that lapsed silently, so a participant lost access with no owner action and no record.",
    ),
    "chat_sessions": Concept(
        name="chat_sessions",
        system_of_record=Store.DISK,
        projections=(Store.REDIS,),
        write_sites=(
            "autobot-backend/chat_history/file_io.py",
            "autobot-backend/chat_history/session.py",
            "autobot-backend/chat_history/cache.py",
            # #18293: writes only the chat:conversation:* LLM-context cache, a
            # projection of these messages -- never a durable copy of a turn.
            "autobot-backend/chat_workflow/conversation.py",
            # #20852: writes only chat:rolling_summary:*, a summary projection of these turns.
            "autobot-backend/chat_history/rolling_summary.py",
        ),
        rebuilt_by="ChatHistoryCacheMixin repopulates a session's cache entry from its session "
        "file on the next load; the file is written atomically and is the session. The "
        "chat:conversation:* LLM-context cache is re-projected from load_session() on a miss "
        "(chat_history/turn_projection.project_turn_pairs). chat:rolling_summary:* is rebuilt "
        "from the same messages by the next rolling-summary refresh "
        "(chat_history/rolling_summary.refresh_summary), which folds the durable turns from the oldest.",
        note="The one system of record for conversation turns (#18293). The per-turn transcript "
        "files that once duplicated them are legacy_conversation_transcripts: read-only.",
    ),
    "chat_attachment_use": Concept(
        name="chat_attachment_use",
        system_of_record=Store.DISK,
        projections=(),
        write_sites=("autobot-backend/chat_attachment_marks.py",),
        rebuilt_by="Nothing copies it: the chat_attachment_marks table in the conversation files SQLite store "
        "is the only home (#20195). It cannot be rebuilt from file rows, which a delete removes.",
        note="Whether a chat ever ran an attachment turn, so every later tool call keeps asking. Durable by "
        "design: losing it silently lifts the approval floor, so there is no evictable copy.",
    ),
    "legacy_conversation_transcripts": Concept(
        name="legacy_conversation_transcripts",
        system_of_record=Store.DISK,
        projections=(),
        # Empty on purpose and pinned by the #18293 guard: nothing writes here any more.
        write_sites=(),
        rebuilt_by="Nothing rebuilds it and nothing writes it. Retired by #18293 in favour of "
        "chat_sessions. No request path reads it -- ownership of a legacy file cannot be "
        "proven -- only the human-run #13293 repair and an approved #17038 backfill.",
        note="NOT an authority for any new turn -- a frozen legacy source. Its files predate "
        "#18293 and are kept until a human approves their disposition through the #17038 "
        "review queue (backfill into chat_sessions, then retire); no agent moves them.",
    ),
    "auth_signing_key": Concept(
        name="auth_signing_key",
        system_of_record=Store.DISK,
        projections=(),
        write_sites=("autobot-backend/auth_middleware.py",),
        rebuilt_by="The PEM on disk is the key. Regenerating it invalidates every issued token, "
        "which is why it is written once and never mirrored.",
    ),
    "auth_sessions": Concept(
        name="auth_sessions",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/auth_middleware.py",),
        rebuilt_by="Losing them logs users out; a new session is created by authenticating again.",
        note="Deliberate exception. A bearer session is a TTL'd capability, not user-owned state "
        "-- every entry is written with setex and the durable identity behind it is "
        "identity_and_rbac's Postgres rows.",
    ),
    "device_pairing_challenge": Concept(
        name="device_pairing_challenge",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/api/mobile_devices.py",),
        rebuilt_by="Losing a challenge means the user rescans the QR code.",
        note="Deliberate exception. The challenge is single-use and TTL'd; the credential it "
        "issues is device_credentials, which is durable in Postgres.",
    ),
    "vnc_desktop_pin": Concept(
        name="vnc_desktop_pin",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/slm_vnc_registry.py",),
        rebuilt_by="Losing the pin re-picks the desktop node deterministically from the SLM registry "
        "(slm_vnc_registry._pick_desktop: hostname, then node id).",
        note="Deliberate exception. The pin is a preference for the last chosen desktop node, shared by "
        "every worker so a viewer and its controls agree; the nodes themselves are the SLM registry's.",
    ),
    "llm_provider_switch": Concept(
        name="llm_provider_switch",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/llm_provider_switch.py",),
        rebuilt_by="Nothing to rebuild: an administrator switches again.",
        note="Deliberate exception (#23730). One operator override shared by every worker, kept until cleared; "
        "the configured providers it chooses between live in settings.",
    ),
    "agent_work_claims": Concept(
        name="agent_work_claims",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot_shared/coordination/work_claims.py",),
        rebuilt_by="The holding agent re-acquires the scope on its next work step.",
        note="Deliberate exception, and the ephemerality is the feature (#15947). A claim says "
        "which agent is holding which scope right now; a claim that outlived its holder would turn "
        "one crashed agent into a permanently blocked project, which is worse than the collision "
        "claims exist to prevent. Every claim carries a TTL and is renewed by its holder, so the "
        "durable record of the work is the a2a Task, never the claim.",
    ),
    "workflow_inapp_notifications": Concept(
        name="workflow_inapp_notifications",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/notification_service.py",),
        rebuilt_by="Nothing to rebuild: a missed in-app notice is re-raised by the next workflow lifecycle event.",
        note="Deliberate exception (#21045). The in-app store holds only workflow-lifecycle notices, in a "
        "Redis list with a 7-day TTL and no durable copy, so it is not a projection of anything. It never "
        "receives router notices; those are durably recorded in the company activity log.",
    ),
    "code_intelligence_analyses": Concept(
        name="code_intelligence_analyses",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/api/code_intelligence_analysis_store.py",),
        rebuilt_by="Nothing to rebuild: an analysis is a point-in-time snapshot of the submitted snippet; "
        "re-running the analysis writes a new one rather than restoring the old.",
        note="Deliberate exception (#18748). The history, trends and compare routes read a bounded "
        "window of recent analyses (count cap and retention TTL, both env-backed); the snippet itself "
        "stays with the caller, so the snapshot is a convenience record, not the only copy of anything.",
    ),
    "terminal_session_state": Concept(
        name="terminal_session_state",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/agent_terminal/session_state.py",),
        rebuilt_by="SessionManager.get_session refreshes a worker's copy from the Redis record before use (#20674).",
        note="Deliberate exception (#20674). A terminal session and its pending approval are live, "
        "TTL'd hot-path state that only has meaning while the session runs; the durable record of a "
        "decision is the approvals mirror row. Each worker's in-memory copy is a cache: it is refreshed "
        "from Redis before a decision, a save is refused when the stored version moved on, and one "
        "decision per approval is claimed atomically.",
    ),
    "approval": Concept(
        name="approval",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=(
            "autobot-backend/services/approval_gate_service.py",
            "autobot-backend/llc/services/approval.py",
        ),
        rebuilt_by="Nothing yet rebuilds a copy: no projection is declared (see note).",
        note="One approval record for every surface (#13421): the `approvals` row is the decision; "
        "any Redis state a surface keeps is a live projection of a PENDING row, never the record of "
        "a decision. Owner decision 2026-10-12: terminal approvals stay live in Redis (hot path, TTL) "
        "and write a mirror row resolved on decide. That Redis state exists today as "
        "`command_approval_manager` and is NOT yet declared a projection here, because its rebuild "
        "from the row does not exist -- slice S2a (#13421) must add it, or this entry is wrong. "
        "`autoresearch_proposal` below is a separate Redis-authoritative concept until S2e/S4 "
        "migrates it.",
    ),
    "autoresearch_proposal": Concept(
        name="autoresearch_proposal",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/knowledge/autonomous_loop.py",),
        rebuilt_by="An expired proposal is re-proposed by the next loop cycle.",
        note="Deliberate exception. The pending-approval payload is a 7-day handoff between the "
        "loop and its operator; the configuration it proposes is durable only once accepted.",
    ),
    "request_idempotency": Concept(
        name="request_idempotency",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/middleware/idempotency_middleware.py",),
        rebuilt_by="Nothing rebuilds it. Losing a key means a replayed request is executed a "
        "second time rather than returning the stored response.",
        note="Deliberate exception, and narrower than it looks. The record is a TTL'd receipt "
        "for one request, not user-owned state -- the durable effect it guards lives in "
        "whatever store the handler itself writes. Declared because Redis is the AUTHORITY "
        "here rather than a projection, which this registry requires justifying (#17450). "
        "It is single-store, so the dual-store guard was never going to surface it: it "
        "belongs by judgement, not because a detector found it.",
    ),
    "agent_live_state": Concept(
        name="agent_live_state",
        system_of_record=Store.PROCESS,
        projections=(Store.REDIS,),
        write_sites=("autobot_shared/coordination/ledger_projection.py",),
        rebuilt_by="initialization.agent_presence_sync._sync_once republishes the whole snapshot "
        "(ledger_projection.publish) every presence sweep; the Redis copy expires after "
        "AUTOBOT_LEDGER_PROJECTION_TTL_S, so a restart or a stopped backend leaves nothing "
        "stale behind. What a process exit loses is the live state itself: presence, "
        "unread peer messages and idle waits are rebuilt only as agents report again.",
        note="Agent presence (incl. AI-stack agents and live sessions), pending peer-message "
        "metadata and idle subscriptions (#18632). Process-local by design (#16947 section 6); "
        "the Redis projection exists only so the SLM admin ledger can read them, per the owner "
        "ruling on #18632. Peer-message content is never projected.",
    ),
    "pre_auth_lockout": Concept(
        name="pre_auth_lockout",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=(
            "autobot-backend/mcp_server/auth_throttle.py",
            "autobot-backend/mcp_server/auth_throttle_store.py",
        ),
        rebuilt_by="Nothing rebuilds it. Losing the Redis state drops back to per-process "
        "counting, where a restart clears every lockout and every failure count.",
        note="NOT a deliberate exception -- a declared inadequacy (#17450). The lockout lives "
        "in an OrderedDict on a module-level singleton, so it is per worker and per "
        "process lifetime. Two consequences: a restart clears it mid-attack, and with "
        "uvicorn --workers N the effective threshold is N x the configured one. The "
        "backend runs --workers 1 today (measured), so the second is latent, not live -- "
        "but nothing ties the throttle's correctness to that value, so raising worker "
        "count for throughput would silently weaken an authentication control. "
        "#8170 already states this exact principle for LLM rate limits and was scoped to "
        "them. Declared here so the weakness is visible to the registry that exists to "
        "surface it, rather than absent from it. Shared state landed with #17450: Redis when it "
        "answers, this per-process path when it does not. Degrading was the owner's "
        "decision -- the worst case equals what shipped before, so it adds no outage "
        "mode and no new attack, where fail-closed would let anyone who can degrade "
        "Redis cause a total auth outage. Every state change is logged, because an "
        "unlogged fallback becomes permanent.",
    ),
    "plugin_enable_state": Concept(
        name="plugin_enable_state",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=("autobot-backend/plugin_enable_state.py",),
        rebuilt_by="Nothing rebuilds it and no copy is kept: the in-memory BasePlugin.status is set from "
        "the row at startup and by the admin enable/disable routes, never read back as a decision.",
        note="Whether an operator has enabled a plugin to run in the backend process (#17421). A plugin is "
        "imported only when its row says enabled, so the decision must survive a restart. Plugins "
        "running before the gate existed are grandfathered as enabled on the first start, each with a "
        "durable audit entry.",
    ),
    "self_model": Concept(
        name="self_model",
        system_of_record=Store.POSTGRES,
        projections=(),
        write_sites=(
            "autobot-slm-backend/services/self_model_store.py",
            "autobot-slm-backend/migrations/add_self_model_tables.py",
        ),
        rebuilt_by="autobot-slm-backend/services/self_model_reconcile.reconcile folds every producer's next batch "
        "(heartbeat inventory, the backend's route/tool/agent/service-health pushes) back into the tables; the "
        "backend holds no copy and reads the model through the SLM API (api/self_model.py).",
        note="Owner decision on #22277 (2026-11-26): SLM Postgres, because the SLM already owns node identity and "
        "the heartbeat. self_model_history is append-only and nothing is ever deleted: a removal is status "
        "'absent' with removed_at.",
    ),
    "voice_realtime_session": Concept(
        name="voice_realtime_session",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/services/voice_realtime_telemetry.py",),
        rebuilt_by="Nothing rebuilds it: a finished record is read back only for the recent-sessions listing. "
        "The per-process map is a fallback for when Redis is off or down, never read ahead of Redis.",
        note="Per-session cost and duration accounting for a realtime voice session (#7421, #21678). "
        "Ephemeral by design: the key carries a TTL of voice_realtime_session_ttl_days and only feeds cap "
        "checks and the recent-sessions view. Redis is shared by every worker, so updates are made under "
        "WATCH/MULTI; a local copy read first would go stale and let session end overwrite another "
        "worker's usage.",
    ),
    "task_events": Concept(
        name="task_events",
        system_of_record=Store.REDIS,
        projections=(),
        write_sites=("autobot-backend/events/stream_manager.py", "autobot-backend/events/task_index.py"),
        rebuilt_by="The record is the Redis streams (global and per-task, trimmed to a bounded history) plus one "
        "payload hash per event. The per-task id sorted set (task_index_prefix) is a projection of the same "
        "store and exists only to find payloads whose stream entry was trimmed: delete_task_events unions it "
        "with the stream, and it is trimmed by age and by cap on every write (events/task_index.py). It is a "
        "deletion aid, not a second original: losing it leaves payloads to their TTL.",
        note="Event replay and audit data for agent tasks. Ephemeral by design: every payload hash and its "
        "index entry expires after AUTOBOT_EVENT_STREAM_DATA_TTL_SECONDS (7 days by default) and the streams are "
        "trimmed (#23255, #23256). Nothing durable reads these back; the in-memory manager is the test double.",
    ),
}


def system_of_record(concept: str) -> Concept:
    """The declared authority for *concept*, for a module that persists it.

    Called at module level by a write site so the declaration sits beside the
    code that writes the copy::

        SYSTEM_OF_RECORD = system_of_record("knowledge_facts")

    Raises:
        KeyError: the concept is not declared. A new persisted concept must be
            added to :data:`STORE_AUTHORITY` before it can be written, which is
            the whole point -- an undeclared concept is one nothing can check.
    """
    try:
        return STORE_AUTHORITY[concept]
    except KeyError:
        raise KeyError(
            f"{concept!r} has no declared system of record. Add it to "
            "autobot_shared/store_authority.py naming the store that is durable and "
            "authoritative for it, and how every other copy is rebuilt from that store (#15663)."
        ) from None
