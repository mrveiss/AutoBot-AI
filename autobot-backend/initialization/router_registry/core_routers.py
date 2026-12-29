# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Core Router Loader

Loads the core API routers, which basic AutoBot functionality needs. They are
imported at module level, so that a missing one fails at once.
"""

import api.config_layers_health  # noqa: F401 — registers KnownProbes.CONFIG_LAYERS (#18843)
import api.embedding_model_health  # noqa: F401 — registers KnownProbes.EMBEDDING_MODEL (#18834)
import api.pricing_health  # noqa: F401 — registers KnownProbes.PRICING probe (GH#6480)
import api.secrets_store_health  # noqa: F401 — registers KnownProbes.SECRETS_STORE probe (#14126)
import api.users_database_health  # noqa: F401 — registers KnownProbes.USERS_DATABASE (#23431)
import api.verifier_model_health  # noqa: F401 — registers KnownProbes.VERIFIER_MODEL (#21844)
import content_reach.health  # noqa: F401 — registers KnownProbes.CONTENT_REACH probe (#10932)

# Core router imports - these are required for basic functionality
from api.adapters import router as adapters_router  # Issue #1403
from api.admin_cleanup_proposals import router as admin_cleanup_proposals_router  # #20567
from api.admin_event_logs import router as admin_event_logs_router  # Issue #4461
from api.admin_field_reseal import router as admin_field_reseal_router  # #20744
from api.admin_kb_wipe import router as admin_kb_wipe_router  # #21048
from api.admin_oauth_bundle_strip import router as admin_oauth_bundle_strip_router  # #13630
from api.admin_org_tier_column import router as admin_org_tier_column_router  # #19997
from api.admin_orphan_repair import router as admin_orphan_repair_router  # #15779, #16927
from api.admin_orphan_storage import router as admin_orphan_storage_router  # #17038, #17039
from api.admin_ownerless_chat_sessions import router as admin_ownerless_chat_sessions_router  # #20030
from api.admin_person_links import router as admin_person_links_router  # #10200
from api.admin_pricing import router as admin_pricing_router  # GH#6480
from api.admin_retention_policies import router as admin_retention_policies_router  # MVA-3145, GH#8995
from api.admin_secret_duplicates import router as admin_secret_duplicates_router  # #17850
from api.agent import router as agent_router
from api.agent_config import router as agent_config_router
from api.agent_org import router as agent_org_router  # #1405
from api.agent_presence import router as agent_presence_router  # #16965
from api.approval_gates import router as approval_gates_router  # #1402
from api.audit import router as audit_router
from api.auth import router as auth_router
from api.benchmarks import router as benchmarks_router  # Issue #9024
from api.browser_mcp import router as browser_mcp_router
from api.canvas import router as canvas_router  # MVA-359
from api.chat import router as chat_router
from api.chat_company_proposals import router as chat_company_proposals_router  # #16905
from api.chat_compare import router as chat_compare_router  # Issue #4414
from api.chat_embed import router as chat_embed_router  # GH#9047
from api.chat_presets import router as chat_presets_router  # GH#8595
from api.chat_trace import router as chat_trace_router  # #19963
from api.collaboration import router as collaboration_router
from api.collaboration_events import router as collaboration_events_router  # #16460
from api.config_revisions import router as config_revisions_router  # #1404
from api.conversation_file_cleanup_admin import router as conversation_file_cleanup_router  # #20234
from api.coordination import router as coordination_router  # #15949
from api.coordination_issue_claims import router as coordination_issue_claims_router  # #18811
from api.coordination_issue_claims_credential import router as issue_claims_credential_router  # #18811
from api.data_storage import router as data_storage_router
from api.database_mcp import router as database_mcp_router
from api.developer import router as developer_router
from api.execution_snapshots import router as execution_snapshots_router  # GH#4458, MVA-2227
from api.files import router as files_router
from api.files_admin_raw import router as files_admin_raw_router  # #21029
from api.filesystem_mcp import router as filesystem_mcp_router
from api.frontend_config import router as frontend_config_router
from api.git_mcp import router as git_mcp_router
from api.http_client_mcp import router as http_client_mcp_router
from api.intelligent_agent import router as intelligent_agent_router
from api.internal_slm_credential_proposals import router as internal_slm_credential_proposals_router  # #20046
from api.internal_slm_legacy_email_approvals import router as internal_slm_legacy_email_approvals_router  # #18395
from api.internal_slm_stale_file_proposals import router as internal_slm_stale_file_proposals_router  # #22033
from api.jwks import auth_router as jwks_auth_router  # #10196
from api.knowledge import router as knowledge_router
from api.knowledge_ai_stack import router as knowledge_ai_stack_router
from api.knowledge_ai_stack_extraction import router as knowledge_ai_stack_extraction_router
from api.knowledge_audit import router as knowledge_audit_router
from api.knowledge_categories import router as knowledge_categories_router
from api.knowledge_chroma import router as knowledge_chroma_router  # MVA-2046
from api.knowledge_claude_memory import router as knowledge_claude_memory_router
from api.knowledge_cognition import router as knowledge_cognition_router
from api.knowledge_collaboration import router as knowledge_collaboration_router
from api.knowledge_collections import router as knowledge_collections_router
from api.knowledge_connector_oauth import router as knowledge_connector_oauth_router
from api.knowledge_connectors import router as knowledge_connectors_router
from api.knowledge_debug import router as knowledge_debug_router
from api.knowledge_grounding import router as knowledge_grounding_router
from api.knowledge_mcp import router as knowledge_mcp_router
from api.knowledge_metadata import router as knowledge_metadata_router
from api.knowledge_organization import router as knowledge_organization_router
from api.knowledge_ownership import router as knowledge_ownership_router
from api.knowledge_population import router as knowledge_population_router
from api.knowledge_rag_feedback import router as knowledge_rag_feedback_router
from api.knowledge_search import router as knowledge_search_router
from api.knowledge_search_analytics import router as knowledge_search_analytics_router
from api.knowledge_search_documentation import router as knowledge_search_documentation_router
from api.knowledge_search_scoped import router as knowledge_search_scoped_router
from api.knowledge_source_liveness import router as knowledge_source_liveness_router  # #17545
from api.knowledge_suggestions import router as knowledge_suggestions_router
from api.knowledge_sync_queue import router as knowledge_sync_queue_router  # Issue #4453
from api.knowledge_tags import router as knowledge_tags_router

# #11072: knowledge_vectorization is included via api/knowledge.py's knowledge_router
# (not registered standalone here) to avoid duplicate OpenAPI operation IDs.
from api.knowledge_verification import router as knowledge_verification_router
from api.live_events import router as live_events_router  # Issue #6229
from api.llm import router as llm_router
from api.llm_providers import router as llm_providers_router
from api.manual_mcp import router as manual_mcp_router
from api.mcp_external_servers import router as mcp_external_servers_router
from api.mcp_registry import router as mcp_registry_router
from api.memory import router as memory_router
from api.mobile_devices import router as mobile_devices_router  # GH#4463
from api.models import router as models_router
from api.overseer_handlers import router as overseer_router
from api.process_management import router as process_management_router  # Issue #1406
from api.prometheus_mcp import router as prometheus_mcp_router
from api.prompts import router as prompts_router
from api.redis import router as redis_router
from api.redis_mcp import router as redis_mcp_router  # Issue #2511
from api.sequential_thinking_mcp import router as sequential_thinking_mcp_router
from api.service_messages import router as service_messages_router
from api.settings import router as settings_router
from api.structured_thinking_mcp import router as structured_thinking_mcp_router
from api.system import router as system_router
from api.telegram_bot import router as telegram_bot_router  # MVA-2074
from api.themes import router as themes_router  # #10472 — pluggable theme packages
from api.transcriber import router as transcriber_router  # Issue #9044, MVA-2186
from api.transcripts import router as transcripts_router  # Issue #9863, MVA-2176
from api.usage import router as usage_router  # Issue #1807
from api.user_management.router import router as user_management_router  # Issue #1801
from api.user_provider_credentials import router as user_provider_credentials_router  # GH#9037
from api.users import router as users_router  # GH#10352 — /api/users/* (preferences) was never registered
from api.vnc_manager import router as vnc_router
from api.vnc_mcp import router as vnc_mcp_router
from api.vnc_proxy import router as vnc_proxy_router
from api.voice import realtime_router as voice_realtime_router
from api.voice import router as voice_router
from api.voice_bundle_admin import bundle_admin_router, bundle_me_router
from api.voice_bundle_user import router as voice_bundle_user_router
from api.voice_stream import router as voice_stream_router
from api.wake_word import router as wake_word_router
from api.websockets import router as websockets_router  # Issue #6229
from package_routes import router as package_routes_router
from plugin_manager import router as plugin_manager_router
from services.knowledge_sync_service import router as knowledge_sync_router

# Issue #729: infrastructure_hosts removed - now served by slm-server


def _get_system_routers() -> list:
    """Get system and settings routers (Issue #560: extracted, #1281: audit, #4461: event-logs)."""
    return [
        (admin_event_logs_router, "", ["admin", "compliance"], "admin_event_logs"),  # Issue #4461
        (admin_pricing_router, "", ["admin", "pricing"], "admin_pricing"),  # GH#6480
        (admin_person_links_router, "", ["admin", "person-links"], "admin_person_links"),  # #10200
        (admin_orphan_repair_router, "", ["admin", "orphan-repair"], "admin_orphan_repair"),  # #15779
        (admin_orphan_storage_router, "", ["admin", "orphan-storage"], "admin_orphan_storage"),  # #17038, #17039
        (
            admin_retention_policies_router,
            "",
            ["admin", "retention"],
            "admin_retention_policies",
        ),  # MVA-3145, GH#8995
        (audit_router, "", ["audit"], "audit"),
        (auth_router, "/auth", ["auth"], "auth"),
        (jwks_auth_router, "/auth", ["auth", "jwks"], "jwks_auth"),  # #10196 /api/auth/jwks
        (service_messages_router, "", ["service-messages"], "service_messages"),
        # #18720: before chat -- chat's POST /chats/{chat_id}/message would capture /chats/embed/message
        (chat_embed_router, "", ["chat", "embed"], "chat_embed"),  # GH#9047
        (chat_router, "", ["chat"], "chat"),
        (chat_compare_router, "", ["chat", "compare"], "chat_compare"),  # Issue #4414
        (chat_presets_router, "", ["chat"], "chat_presets"),  # GH#8595
        (chat_trace_router, "", ["chat"], "chat_trace"),  # #19963: read-only trace of one session
        (benchmarks_router, "", ["benchmarks"], "benchmarks"),  # Issue #9024
        (collaboration_router, "", ["collaboration"], "collaboration"),
        (collaboration_events_router, "", ["collaboration"], "collaboration_events"),  # #16460
        (telegram_bot_router, "", ["telegram-bot", "integrations"], "telegram_bot"),  # MVA-2074
        (system_router, "/system", ["system"], "system"),
        (settings_router, "/settings", ["settings"], "settings"),
        (usage_router, "/usage", ["usage", "analytics"], "usage"),  # Issue #1807
        (user_management_router, "", ["user-management"], "user_management"),  # Issue #1801
        (user_provider_credentials_router, "", ["user-provider-credentials"], "user_provider_credentials"),  # GH#9037
        # GH#10352 — users_router carries its own prefix="/users" → register with
        # empty prefix so the loop yields /api/users/* (was never registered → 404)
        (users_router, "", ["users"], "users"),
        (mobile_devices_router, "/devices", ["devices", "integrations"], "mobile_devices"),  # GH#4463
        (data_storage_router, "", ["data-storage"], "data_storage"),
        (conversation_file_cleanup_router, "/conversation-files", ["conversation-files"], "conversation_file_cleanup"),
        (chat_company_proposals_router, "", ["chat-company-proposals"], "chat_company_proposals"),  # #16905
        (prompts_router, "/prompts", ["prompts"], "prompts"),
        (frontend_config_router, "", ["frontend-config"], "frontend_config"),
    ]


def _get_core_knowledge_routers() -> list:
    """Get core knowledge base routers.

    Helper for _get_knowledge_routers() (Issue #679).
    """
    return [
        (knowledge_router, "/knowledge_base", ["knowledge"], "knowledge"),
        (knowledge_audit_router, "", ["knowledge-audit"], "knowledge_audit"),
        (knowledge_source_liveness_router, "", ["knowledge"], "knowledge_source_liveness"),  # #17545
        (
            knowledge_chroma_router,
            "",
            ["knowledge-chroma"],
            "knowledge_chroma",
        ),  # MVA-2046
        (
            knowledge_search_router,
            "/knowledge_base",
            ["knowledge-search"],
            "knowledge_search",
        ),
        (
            knowledge_search_analytics_router,
            "/knowledge_base",
            ["knowledge-search"],
            "knowledge_search_analytics",
        ),
        (
            knowledge_search_scoped_router,
            "",
            ["knowledge-search-scoped"],
            "knowledge_search_scoped",
        ),
        (
            knowledge_verification_router,
            "/knowledge_base",
            ["knowledge-verification"],
            "knowledge_verification",
        ),
        (
            knowledge_rag_feedback_router,
            "/knowledge_base",
            ["knowledge-rag-feedback"],
            "knowledge_rag_feedback",
        ),
        (
            knowledge_cognition_router,
            "/knowledge",
            ["knowledge-cognition"],
            "knowledge_cognition",
        ),
    ]


def _get_knowledge_organization_routers() -> list:
    """Get knowledge organization and metadata routers.

    Helper for _get_knowledge_routers() (Issue #679).
    """
    return [
        (
            knowledge_tags_router,
            "/knowledge_base",
            ["knowledge-tags"],
            "knowledge_tags",
        ),
        (
            knowledge_categories_router,
            "/knowledge_base",
            ["knowledge-categories"],
            "knowledge_categories",
        ),
        (
            knowledge_collections_router,
            "/knowledge_base",
            ["knowledge-collections"],
            "knowledge_collections",
        ),
        (
            knowledge_suggestions_router,
            "/knowledge_base",
            ["knowledge-suggestions"],
            "knowledge_suggestions",
        ),
        (
            knowledge_metadata_router,
            "/knowledge_base",
            ["knowledge-metadata"],
            "knowledge_metadata",
        ),
        (
            knowledge_connectors_router,
            "",
            ["knowledge-connectors"],
            "knowledge_connectors",
        ),
        (
            knowledge_connector_oauth_router,
            "",
            ["knowledge-connectors-oauth"],
            "knowledge_connector_oauth",
        ),
        (
            knowledge_population_router,
            "/knowledge_base",
            ["knowledge-population"],
            "knowledge_population",
        ),
        (
            knowledge_claude_memory_router,
            "/knowledge_base",
            ["knowledge-population"],
            "knowledge_claude_memory",
        ),
    ]


def _get_knowledge_collaboration_routers() -> list:
    """Get knowledge collaboration routers (Issue #688, #679, #1284: sync).

    Helper for _get_knowledge_routers() (Issue #679).
    """
    return [
        (
            knowledge_ownership_router,
            "/knowledge_base",
            ["knowledge-ownership"],
            "knowledge_ownership",
        ),
        (
            knowledge_collaboration_router,
            "",
            ["knowledge-collaboration"],
            "knowledge_collaboration",
        ),
        (
            knowledge_organization_router,
            "",
            ["knowledge-organization"],
            "knowledge_organization",
        ),
        (
            knowledge_sync_router,
            "",
            ["knowledge-sync"],
            "knowledge_sync",
        ),
    ]


def _get_knowledge_feature_routers() -> list:
    """Get additional knowledge feature routers."""
    return [
        (
            knowledge_ai_stack_router,
            "/knowledge_base",
            ["knowledge-enhanced", "knowledge-ai"],
            "knowledge_ai_stack",
        ),
        (
            knowledge_ai_stack_extraction_router,
            "/knowledge_base",
            ["knowledge-ai-extraction"],
            "knowledge_ai_stack_extraction",
        ),
        # NOTE (#17325): knowledge_boards and knowledge_search_aggregator are not mounted here --
        # api/knowledge.py includes both into the knowledge router mounted above, which registers first.
        (
            knowledge_debug_router,
            "/knowledge_base",
            ["knowledge-debug"],
            "knowledge_debug",
        ),
        (
            knowledge_grounding_router,
            "/knowledge_base",
            ["knowledge-grounding"],
            "knowledge_grounding",
        ),
        (
            knowledge_search_documentation_router,
            "/knowledge_base",
            ["knowledge-multi-source"],
            "knowledge_search_documentation",
        ),
        # #11072: knowledge_vectorization is NOT registered here — api/knowledge.py
        # already includes it into knowledge_router (mounted at /knowledge_base),
        # so a second standalone mount at the same prefix produced duplicate
        # OpenAPI operation IDs (get_/clear_failed_vectorization_jobs) and api.ts
        # drift. The knowledge_router include is the single source.
        # Issue #4453: document sync queue admin endpoints
        (
            knowledge_sync_queue_router,
            "",
            ["knowledge-sync-queue"],
            "knowledge_sync_queue",
        ),
    ]


def _get_knowledge_routers() -> list:
    """Get knowledge base routers (Issue #560: extracted, #688: ownership, #679: full collaboration)."""
    return (
        _get_core_knowledge_routers()
        + _get_knowledge_organization_routers()
        + _get_knowledge_collaboration_routers()
        + _get_knowledge_feature_routers()
    )


def _get_service_routers() -> list:
    """Get LLM, Redis, voice, and VNC routers (#560: extracted, #729: infra removed)."""
    routers = [
        (llm_router, "/llm", ["llm"], "llm"),
        (llm_providers_router, "/llm", ["llm", "providers"], "llm_providers"),
        (models_router, "/models", ["models"], "models"),
        (adapters_router, "/adapters", ["adapters"], "adapters"),
        (redis_router, "/redis", ["redis"], "redis"),
        (
            execution_snapshots_router,
            "",
            ["execution", "snapshots"],
            "execution_snapshots",
        ),  # GH#4458, MVA-2227
        (voice_realtime_router, "/voice", ["voice"], "voice_realtime"),
        (voice_router, "/voice", ["voice"], "voice"),
        (bundle_me_router, "/voice", ["voice", "rbac"], "voice_bundle_me"),
        (bundle_admin_router, "", ["admin", "voice", "rbac"], "voice_bundle_admin"),
        (voice_bundle_user_router, "/voice", ["voice", "rbac"], "voice_bundle_user"),
        (voice_stream_router, "/voice", ["voice", "websocket"], "voice_stream"),
        (wake_word_router, "/wake_word", ["wake_word", "voice"], "wake_word"),
        (
            transcriber_router,
            "",
            ["transcriber"],
            "transcriber",
        ),  # Issue #9044, MVA-2186
        (
            transcripts_router,
            "",
            ["transcriber"],
            "transcripts",
        ),  # Issue #9863, MVA-2176
        (websockets_router, "", ["websockets"], "websockets"),  # Issue #6229
        (live_events_router, "", ["live-events"], "live_events"),  # Issue #6229
        (vnc_router, "/vnc", ["vnc"], "vnc"),
        (vnc_proxy_router, "/vnc-proxy", ["vnc-proxy"], "vnc_proxy"),
        # Issue #729: infrastructure_hosts removed - now served by slm-server
    ]
    return routers


def _get_mcp_routers() -> list:
    """Get MCP bridge routers (Issue #560: extracted)."""
    return [
        (knowledge_mcp_router, "/knowledge", ["knowledge_mcp", "mcp"], "knowledge_mcp"),
        (vnc_mcp_router, "/vnc", ["vnc", "mcp"], "vnc_mcp"),
        (mcp_registry_router, "/mcp", ["mcp", "registry"], "mcp_registry"),
        (mcp_external_servers_router, "/mcp", ["mcp", "mcp-external-servers"], "mcp_external_servers"),
        (
            sequential_thinking_mcp_router,
            "/sequential_thinking",
            ["sequential_thinking_mcp", "mcp"],
            "sequential_thinking_mcp",
        ),
        (
            structured_thinking_mcp_router,
            "/structured_thinking",
            ["structured_thinking_mcp", "mcp"],
            "structured_thinking_mcp",
        ),
        (
            filesystem_mcp_router,
            "/filesystem",
            ["filesystem_mcp", "mcp"],
            "filesystem_mcp",
        ),
        (browser_mcp_router, "/browser", ["browser_mcp", "mcp"], "browser_mcp"),
        (
            http_client_mcp_router,
            "/http_client",
            ["http_client_mcp", "mcp"],
            "http_client_mcp",
        ),
        (database_mcp_router, "/database", ["database_mcp", "mcp"], "database_mcp"),
        (git_mcp_router, "/git", ["git_mcp", "mcp"], "git_mcp"),
        (
            prometheus_mcp_router,
            "/prometheus",
            ["prometheus_mcp", "mcp"],
            "prometheus_mcp",
        ),
        (redis_mcp_router, "/redis", ["redis_mcp", "mcp"], "redis_mcp"),  # Issue #2511
        (
            manual_mcp_router,
            "/manual",
            ["manual_mcp", "mcp"],
            "manual_mcp",
        ),  # Issue #4256
    ]


def _get_agent_routers() -> list:
    """Get agent and utility routers (Issue #560: extracted)."""
    return [
        (agent_router, "/agent", ["agent"], "agent"),
        (approval_gates_router, "", ["approval-gates"], "approval_gates"),
        (config_revisions_router, "", ["config-revisions"], "config_revisions"),
        (agent_config_router, "/agent_config", ["agent_config"], "agent_config"),
        (
            intelligent_agent_router,
            "/intelligent_agent",
            ["intelligent_agent"],
            "intelligent_agent",
        ),
        (overseer_router, "/overseer", ["overseer", "agent"], "overseer"),
        (agent_org_router, "/agents", ["agent-org"], "agent_org"),
        (agent_presence_router, "", ["agent-presence"], "agent_presence"),  # #16965
        (coordination_router, "/coordination", ["coordination", "agent"], "coordination"),
        # Beside, not inside, coordination_router: they admit the issue-claims credential (#18811).
        # Credentials first, so /issue-claims/credentials is never matched as an issue {number}.
        (issue_claims_credential_router, "/coordination", ["coordination"], "issue_claims_credential"),
        (coordination_issue_claims_router, "/coordination", ["coordination"], "coordination_issue_claims"),
        (files_router, "/files", ["files"], "files"),
        (files_admin_raw_router, "/files", ["files"], "files_admin_raw"),  # #21029
        (developer_router, "/developer", ["developer"], "developer"),
        (memory_router, "/memory", ["memory"], "memory"),
        (
            process_management_router,
            "",
            ["process-management"],
            "process_management",
        ),
    ]


def _get_plugin_routers() -> list:
    """Plugin management routers (#730), and the one dispatcher for every package's routes (#18015).

    Prefixes are empty: the paths carry /plugins, /packages and /themes, and the loop adds /api (#1105, #10472).
    """
    return [
        (plugin_manager_router, "", ["plugins"], "plugin_manager"),
        (package_routes_router, "", ["packages"], "package_routes"),  # #18015: one dispatcher for every package
        (themes_router, "", ["themes"], "themes"),  # #10472
    ]


def _get_canvas_routers() -> list:
    """Canvas routers (MVA-359)."""
    return [
        (canvas_router, "", ["canvas"], "canvas"),
    ]


def _get_credential_admin_routers() -> list:
    """Admin routers that PROPOSE rewriting stored data; execution needs human approval (#13630, #17038, #19997)."""
    return [
        (admin_oauth_bundle_strip_router, "", ["admin", "oauth-bundle-strip"], "admin_oauth_bundle_strip"),
        (admin_org_tier_column_router, "", ["admin", "org-tier-column"], "admin_org_tier_column"),
        (internal_slm_credential_proposals_router, "", ["internal", "slm"], "internal_slm_credential_proposals"),
        (internal_slm_stale_file_proposals_router, "", ["internal", "slm"], "internal_slm_stale_file_proposals"),
        (
            internal_slm_legacy_email_approvals_router,
            "",
            ["internal", "slm"],
            "internal_slm_legacy_email_approvals",
        ),
        (admin_cleanup_proposals_router, "", ["admin", "cleanup-proposals"], "admin_cleanup_proposals"),
        (admin_secret_duplicates_router, "", ["admin", "secret-duplicates"], "admin_secret_duplicates"),  # #17850
        (
            admin_ownerless_chat_sessions_router,
            "",
            ["admin", "ownerless-chat-sessions"],
            "admin_ownerless_chat_sessions",
        ),
        (admin_kb_wipe_router, "", ["admin", "knowledge-wipe"], "admin_kb_wipe"),
        (admin_field_reseal_router, "", ["admin", "field-seal"], "admin_field_reseal"),  # #20744
    ]


def load_core_routers():
    """
    Load and return core API routers (Issue #560: decomposed, #730: plugins).

    Core routers provide essential functionality and should always be available.
    These routers are imported at module level to ensure they fail fast if missing.

    Returns:
        list: List of tuples in format (router, prefix, tags, name)
              - router: FastAPI APIRouter instance
              - prefix: URL prefix for the router (e.g., "/system")
              - tags: List of OpenAPI tags for documentation
              - name: Identifier for logging/debugging
    """
    routers = []
    routers.extend(_get_system_routers())
    routers.extend(_get_knowledge_routers())
    routers.extend(_get_service_routers())
    routers.extend(_get_mcp_routers())
    routers.extend(_get_agent_routers())
    routers.extend(_get_plugin_routers())
    routers.extend(_get_canvas_routers())
    routers.extend(_get_credential_admin_routers())  # #13630
    return routers
