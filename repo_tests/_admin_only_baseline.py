# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The admin-only surfaces the main app has today (#17812, #19843). The list only shrinks.

It is a record of work to do, not an exemption. An entry leaves when its surface moves to the SLM, or when the backend
route behind it opens to ordinary users because the screen is theirs after all.

What the list cannot show is set out in ``docs/developer/SLM_MAIN_APP_BOUNDARY.md``: a panel that mixes open and
admin-only calls, and an admin-only panel inside an open screen other than the preferences.
"""

from __future__ import annotations

_MIXED = "#17811: a platform-wide section of the mixed SettingsView"
_MOVE = "#17811: a platform-wide screen"
_ADMIN_ROUTE = "its route requires an administrator"
_REFUSED = "everybody may open it, and the backend refuses every call of an ordinary user"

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
    # Nobody has judged these server-wide: the router and the backend disagree about who they are for.
    "components/analytics/CodeGenerationDashboard.vue": _REFUSED,
    "components/analytics/ConversationFlowDashboard.vue": _REFUSED,
    "components/analytics/LogPatternDashboard.vue": _REFUSED,
    "components/analytics/TechnicalDebtDashboard.vue": _REFUSED,
    "components/security/ThreatIntelligenceDashboard.vue": _REFUSED,
    "components/security/ThreatIntelligenceSettings.vue": _REFUSED,
    "views/AgentRegistryView.vue": _REFUSED,
    "views/AuditLogsView.vue": _REFUSED,
    "views/BrowserAutomationView.vue": _REFUSED,
    "views/BusinessIntelligenceView.vue": _REFUSED,
    "views/ErrorMonitoringView.vue": _REFUSED,
    "views/EvolutionView.vue": _REFUSED,
    "views/ExperimentDashboard.vue": _REFUSED,
}
