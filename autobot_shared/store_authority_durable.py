# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concepts whose system of record is Postgres, ChromaDB or disk (#15663).

Declare a new one here; ``store_authority`` states the rules and composes the table.
"""

from __future__ import annotations

from autobot_shared.store_authority_types import Concept, Store

_FACTS = "autobot-backend/knowledge/facts.py"

DURABLE_CONCEPTS: dict[str, Concept] = {
    "knowledge_facts": Concept(
        name="knowledge_facts",
        system_of_record=Store.POSTGRES,
        projections=(Store.REDIS, Store.CHROMADB),
        write_sites=(
            _FACTS,
            "autobot-backend/knowledge/fact_store.py",
            "autobot-backend/knowledge/fact_entries.py",  # the projections a store, update or rebuild writes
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
            "autobot-backend/llc/scheduler/run_resume.py",
        ),
        rebuilt_by="SessionCheckpointer re-adds due agents to the heartbeat sorted set from the "
        "run rows; the checkout keys are NX locks with a TTL and the H2A brief is a TTL cache. "
        "A provider's wait is the run's retry_after, read again before a resume; its score only says when to look. "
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
    "code_search_index": Concept(
        name="code_search_index",
        system_of_record=Store.DISK,
        projections=(Store.REDIS,),
        write_sites=(
            "autobot-backend/agents/npu_code_search_agent.py",
            "autobot-backend/agents/npu_code_search_store.py",
            "autobot-backend/agents/npu_code_search_reader.py",
        ),
        rebuilt_by="NPUCodeSearchAgent.index_codebase(root, force_reindex=True, source_id=...) reads the files "
        "again (POST /api/code-search/index); a cached search is made again by the next search.",
        note="The files of the indexed folder are the record. One source's index record, file entries, "
        "language and element sets are derived from them, and cached searches from those (a semantic one may "
        "instead hold knowledge base results); each has a TTL (#24409). "
        "The agent also keeps, in process memory, whether a source's last search used the NPU: a restart "
        "forgets it until that source is searched again.",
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
        "complete one finished, and a re-run writes a new account rather than rebuilding the old. "
        "Nor is the pointer to the live result set: only the next complete full run writes it again.",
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
}
