# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The admin-only surfaces the main app has today (#17812, #19843), and the routes the detector cannot answer for.

Both tables only shrink, compared with the base commit. A surface is a record of work to do, not an exemption: it leaves
when it moves to the SLM, or when the server answers ordinary users because the screen is theirs after all.

A key the base does not have is added only with a line in ``FREEZE_ONCE``, which the review of that change sees: a
recorded screen or panel renamed, moved or split; a screen that becomes admin-only because the server now refuses
others; a detector that reads more than it did. The line says which, and names the issue.

What the list cannot show is set out in ``docs/developer/SLM_MAIN_APP_BOUNDARY.md``.
"""

from __future__ import annotations

_MIXED = "#17811: a platform-wide section of the mixed SettingsView"
_MOVE = "#17811: a platform-wide screen"
_ADMIN_ROUTE = "its route requires an administrator"

#: ``{surface: why it is here}``. A panel reads ``<screen>#<component>``.
RECORDED = {
    # The six surfaces named in #17811. SettingsView is one of them, by its platform-wide panels.
    "views/SettingsView.vue#components/desktop/ConnectionSettingsPanel.vue": _MIXED,
    "views/SettingsView.vue#components/schedulers/SchedulerToggles.vue": _MIXED,
    "views/SettingsView.vue#components/settings/ApiKeySetupWizard.vue": _MIXED,
    "views/SettingsView.vue#components/settings/FeatureFlagsSettingsPanel.vue": _MIXED,
    "views/SettingsView.vue#components/settings/SharedTokenRevoke.vue": _MIXED,
    "views/SettingsView.vue#components/settings/TelegramSettingsPanel.vue": _MIXED,
    "views/AdminMcpServersView.vue": _MOVE,
    "views/AdminPermissionScopesView.vue": _MOVE,
    "views/AdminPricingView.vue": _MOVE,
    "views/AdminSandboxView.vue": _MOVE,
    "views/AdminUsersView.vue": _MOVE,
    # Found by the same rule, not named in #17811.
    "components/knowledge/ChromaDBExplorer.vue": _ADMIN_ROUTE,
    "components/layout/AdminLayout.vue": _ADMIN_ROUTE,
    "views/AdminCleanupProposalsView.vue": _ADMIN_ROUTE,
    "views/AdminConversationsView.vue": _ADMIN_ROUTE,
    "views/AdvancedControlView.vue": _ADMIN_ROUTE,
    "views/BudgetPolicies.vue": _ADMIN_ROUTE,
    "views/DevSpeedupView.vue": _ADMIN_ROUTE,
    "views/ProviderFallbackView.vue": _ADMIN_ROUTE,
    "views/SystemHealthView.vue": _ADMIN_ROUTE,
    "views/secrets/AuditLogView.vue": _ADMIN_ROUTE,
    "views/secrets/LlmApiKeysView.vue": _ADMIN_ROUTE,
    "components/analytics/CodeGenerationDashboard.vue": _ADMIN_ROUTE,
    "components/analytics/CodeReviewDashboard.vue": _ADMIN_ROUTE,
    "components/analytics/CodebaseAnalytics.vue": _ADMIN_ROUTE,
    "components/analytics/CodeQualityDashboard.vue": _ADMIN_ROUTE,
    "components/analytics/CodebaseAnalyticsLanding.vue": _ADMIN_ROUTE,
    "components/analytics/ConversationFlowDashboard.vue": _ADMIN_ROUTE,
    "components/analytics/LogPatternDashboard.vue": _ADMIN_ROUTE,
    "components/analytics/PerformanceAnalysisDashboard.vue": _ADMIN_ROUTE,
    "components/analytics/PrecommitHookDashboard.vue": _ADMIN_ROUTE,
    "components/analytics/TechnicalDebtDashboard.vue": _ADMIN_ROUTE,
    "components/security/ThreatIntelligenceDashboard.vue": _ADMIN_ROUTE,
    "components/security/ThreatIntelligenceSettings.vue": _ADMIN_ROUTE,
    "views/AuditLogsView.vue": _ADMIN_ROUTE,
    "views/BrowserAutomationView.vue": _ADMIN_ROUTE,
    "views/BusinessIntelligenceView.vue": _ADMIN_ROUTE,
    "views/ErrorMonitoringView.vue": _ADMIN_ROUTE,
    "views/EvolutionView.vue": _ADMIN_ROUTE,
    "views/ExperimentDashboard.vue": _ADMIN_ROUTE,
}

_REGISTERED_BY_A_CALL = "registered by a call, not by a decorator"
_IN_A_FUNCTION = "a router built inside a function"
#: ``{route or router: why the detector cannot answer for it}``. A call to one neither flags nor clears a surface.
UNKNOWN_ROUTES = {
    "POST /api/analytics/bug-prediction/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "POST /api/analytics/codebase/analytics/dependencies/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "POST /api/analytics/codebase/analytics/import-tree/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "POST /api/analytics/codebase/duplicates/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "POST /api/analytics/codebase/patterns/summary/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "POST /api/analytics/codebase/patterns/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "POST /api/analytics/dashboard/overview/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "POST /api/code-intelligence/security/score/tasks/clear-stuck": _REGISTERED_BY_A_CALL,
    "autobot-backend/middleware/builtin/transcriber_extension.py: includes ai_router": _IN_A_FUNCTION,
    "autobot-backend/middleware/builtin/transcriber_extension.py: includes export_router": _IN_A_FUNCTION,
    "autobot-backend/middleware/builtin/transcriber_extension.py: includes kb_router": _IN_A_FUNCTION,
    "autobot-backend/middleware/builtin/transcriber_extension.py: includes projects_router": _IN_A_FUNCTION,
    "autobot-backend/middleware/builtin/transcriber_extension.py: includes recordings_router": _IN_A_FUNCTION,
    "autobot-backend/middleware/builtin/transcriber_extension.py: includes transcripts_router": _IN_A_FUNCTION,
}

#: ``{key of either table: why it is added, with the issue}``. Inert once the base has the key; it leaves with its key.
FREEZE_ONCE: dict[str, str] = {
    "components/analytics/CodeReviewDashboard.vue": "#24383: every route of its router now asks for an administrator",
    "components/analytics/CodebaseAnalytics.vue": "#24383: the project page shows data only administrators may read",
}
