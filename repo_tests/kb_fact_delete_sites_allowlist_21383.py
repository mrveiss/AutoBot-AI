# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Data for ``kb_destructive_paths_guard_21383_test.py``: the functions that delete a fact or vector rows.

Keyed ``file::function`` -> reason, so a new function in a listed file is still a new hit. Reasons: ``GATED`` (runs
only after a #17038 approval), ``OWN_ACT`` (a person deletes what they named), ``PRIMITIVE`` (the knowledge base's
own delete, its callers are the hits), ``REPLACE`` (a re-ingest or sync removes what it replaces), ``DERIVED`` (an
index rebuilt from a record kept elsewhere), ``SCHEDULED`` (a standing retention or pruning job, no proposal),
``NOT_KNOWLEDGE`` (chat memory, code analytics, caches, job records), ``ADAPTER`` (a vector-store method), and
``TRACKED_GAP #21383`` (a knowledge delete that should propose and does not). THIS MAPPING ONLY SHRINKS otherwise.
"""

from __future__ import annotations

_B = "autobot-backend/"
_PRIMITIVE = "PRIMITIVE: the knowledge base's own delete; its callers are detected"
_SYNC = "REPLACE: a sync removes the facts of a file that changed or left the watched source"
_DERIVED_DOCS = "DERIVED: the docs index, rebuilt from the documentation files"
_CHAT = "NOT_KNOWLEDGE: chat memory rows"
_CODE = "NOT_KNOWLEDGE: code analytics rows, rebuilt by indexing the source"
_CACHE = "NOT_KNOWLEDGE: query or retrieval cache entries"
_ENTITY = "DERIVED: the search entry of a record kept in the database"
_ADAPTER = "ADAPTER: the vector-store's own delete method"

FACT_DELETE_SITES: dict[str, str] = {
    # approved
    _B + "services/kb_collection_delete_action.py::_run_selected_delete": "GATED: approved selected facts",
    _B + "services/kb_collection_delete_action.py::selected_facts_count": "GATED: a count only (confirm=False)",
    _B + "services/kb_maintenance_delete_action.py::_apply": "GATED: approved maintenance entries",
    _B + "services/kb_wipe_chroma.py::_empty": "GATED: the approved knowledge-base wipe",
    _B + "knowledge_sync_removal_proposals.py::_remove_one": "GATED: a fact named by an approved sync removal",
    _B + "services/connector_key_proposals.py::_remove_one": "GATED: an entry named by an approved key removal",
    # a person's own act
    _B + "api/knowledge_maintenance.py::delete_fact": "OWN_ACT: an admin deletes the one fact they name",
    _B + "api/knowledge_verification.py::reject_fact": "OWN_ACT: a reviewer rejects the one pending fact",
    _B
    + "api/chat_sessions_delete_cleanup.py::_cleanup_knowledge_base_facts": (
        "OWN_ACT: a person deletes their chat, with the facts it created"
    ),
    # the knowledge base's own methods
    _B + "knowledge/bulk.py::BulkOperationsMixin.bulk_delete.bounded_delete": _PRIMITIVE,
    _B
    + "knowledge/maintenance_cleanup.py::MaintenanceCleanupMixin._apply_cleanup": (
        "PRIMITIVE: cleanup() applies only an approved list; a new cleanup() caller is not detected"
    ),
    _B + "knowledge/collection_bulk.py::CollectionBulkMixin._delete_fact_completely": _PRIMITIVE,
    _B + "knowledge/selected_delete.py::SelectedFactsDeleteMixin._delete_selected_one": _PRIMITIVE,
    _B + "knowledge/maintenance_cleanup.py::MaintenanceCleanupMixin.delete_fact_as_listed": _PRIMITIVE,
    _B + "knowledge/fact_delete.py::delete_fact_vector": _PRIMITIVE,
    _B + "knowledge/fact_delete.py::FactDeleteMixin.delete_fact_if_unchanged": _PRIMITIVE,
    _B + "knowledge/fact_delete.py::FactDeleteMixin._delete_row_and_projections": _PRIMITIVE,
    _B + "knowledge/fact_delete.py::FactDeleteMixin._delete_single_fact_for_session": _PRIMITIVE,
    _B + "knowledge/fact_projection.py::FactProjectionMixin._durable_delete": _PRIMITIVE,
    # replaced or derived data
    _B + "knowledge/document_ingest.py::_drop_chunk": "REPLACE: old chunks of a re-ingested document",
    _B + "knowledge/document_ingest.py::_drop_orphans": "REPLACE: the ingest record of that document",
    _B + "knowledge_sync_replacement.py::_delete_fact_safe": _SYNC,
    _B + "knowledge_sync_replacement.py::_delete_one": _SYNC,
    _B + "services/kb_watch_ingest.py::_delete_one": _SYNC,
    _B + "knowledge/embedding_switch.py::_replay_pending": "DERIVED: vectors rebuilt from the fact rows",
    _B + "knowledge/vector_repair.py::VectorIndexRepair._delete_rows": "DERIVED: stale vectors of the fact rows",
    _B + "services/documentation_watcher.py::DocumentationWatcherService._handle_deletion": _DERIVED_DOCS,
    _B + "services/knowledge/doc_index_orphans.py::_delete_rows": _DERIVED_DOCS,
    _B + "tasks/knowledge_tasks.py::_delete_orphans": _DERIVED_DOCS,
    _B + "llc/kb/capability_indexer.py::AgentCapabilityIndexer.remove": _ENTITY,
    _B + "llc/services/goal.py::GoalService._delete_from_chromadb": _ENTITY,
    _B + "llc/services/template.py::_remove_template_from_kb": _ENTITY,
    _B + "services/mesh_brain/node_promoter.py::NodePromoter._demote_node": _ENTITY,
    # scheduled, no proposal
    _B
    + "tasks/knowledge_retention.py::_delete_expired_fact": (
        "SCHEDULED: retention an operator switches on (AUTOBOT_KB_RETENTION_DAYS, 0 = off)"
    ),
    _B
    + "knowledge/fact_delete.py::FactDeleteMixin._prune_chosen_facts": (
        "SCHEDULED: the consolidation prune, with a preview run and a per-run limit (#12631)"
    ),
    # not knowledge-base data
    _B + "api/knowledge_vectorization.py::delete_vectorization_job": "NOT_KNOWLEDGE: a job record",
    _B
    + "api/knowledge_vectorization.py::clear_failed_vectorization_jobs._clear_failed_jobs": (
        "NOT_KNOWLEDGE: job records"
    ),
    _B + "api/memory_privacy.py::_amend_verbatim": _CHAT,
    _B + "memory/trajectory_sessions.py::_delete_tagged": _CHAT,
    _B + "memory/trajectory_sessions.py::_delete_untagged": _CHAT,
    _B + "memory/trajectory_store.py::TrajectoryStore.capture": _CHAT,
    _B + "memory/trajectory_store.py::TrajectoryStore.consolidate": _CHAT,
    _B + "memory/transparency.py::_forget_trajectory": _CHAT,
    _B + "memory/verbatim_store.py::VerbatimStore.delete_chunk": _CHAT,
    _B + "memory/verbatim_store.py::VerbatimStore.delete_session": _CHAT,
    _B + "api/codebase_analytics/chromadb_storage.py::_delete_source_documents": _CODE,
    _B + "api/codebase_analytics/collection_retirement.py::purge_source_generations": _CODE,
    _B + "knowledge/code_generations.py::RunRecords.delete": _CODE,
    _B + "api/codebase_analytics/run_status.py::delete_run_record": _CODE,
    _B + "code_intelligence/pattern_analysis/storage.py::delete_pattern": _CODE,
    _B + "code_intelligence/pattern_analysis/storage.py::clear_patterns": _CODE,
    _B + "services/code_graph_unscoped_cleanup.py::_delete_sync": _CODE,
    _B + "services/knowledge/code_graph_prune.py::delete_source_graph": _CODE,
    _B + "services/semantic_query_cache.py::delete_chroma_entry": _CACHE,
    _B + "services/semantic_query_cache.py::SemanticQueryCache._maybe_evict": _CACHE,
    _B + "services/semantic_query_cache.py::SemanticQueryCache._purge": _CACHE,
    _B + "services/topic_retrieval_cache.py::TopicRetrievalCache._maybe_evict": _CACHE,
    _B + "knowledge/backends/async_memory_adapter.py::AsyncInMemoryCollection.delete": _ADAPTER,
    _B + "utils/async_chromadb_client.py::AsyncChromaCollection.delete": _ADAPTER,
    # known gaps
    _B
    + "api/knowledge_organization.py::_delete_expired_facts": (
        "TRACKED_GAP #21383: DELETE /knowledge/organization/cleanup deletes with no proposal; the owner's decision "
        "on it is open"
    ),
    _B
    + "temporal_knowledge_manager.py::TemporalKnowledgeManager._delete_invalidated_fact": (
        "TRACKED_GAP #21383: automatic expiry deletes facts with no proposal"
    ),
}
