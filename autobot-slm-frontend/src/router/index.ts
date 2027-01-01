// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Vue Router Configuration
 *
 * Handles routing and authentication guards.
 */

import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import slmApiClient from '@/utils/ApiClient'
import { monitoringChildren } from './monitoringRoutes'
import { platformSwitchRoutes } from './platformSwitchRoutes'

// One-time wizard completion check (Issue #1294)
let wizardCheckDone = false

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { title: 'Login', requiresAuth: false }
    },
    {
      // Issue #576: SSO callback handler for OAuth2/SAML redirects
      path: '/sso-callback',
      name: 'sso-callback',
      component: () => import('@/views/SSOCallbackView.vue'),
      meta: { title: 'SSO Login', requiresAuth: false },
    },
    {
      // Issue #1294: Setup wizard — guided first-run fleet configuration
      path: '/setup',
      name: 'setup',
      component: () => import('@/views/SetupWizardView.vue'),
      meta: { title: 'Setup Wizard', admin: true }
    },
    {
      path: '/',
      redirect: '/fleet',
      meta: { admin: true },
    },
    {
      path: '/fleet/:tab?',
      name: 'fleet',
      component: () => import('@/views/FleetOverview.vue'),
      meta: { title: 'Fleet Overview', admin: true },
      beforeEnter: (to) => {
        if (!to.params.tab) {
          return { name: 'fleet', params: { tab: 'nodes' }, replace: true }
        }
      },
    },
    {
      // Issue #4762 wired ServicesView as a direct route (was a redirect to
      // /orchestration/per-node). Issue #15224 reverses that: every
      // ServicesView capability (live WebSocket status, progress-tracked
      // restart-all, Redis service panel) now lives in the Orchestration
      // per-node tab, so this is a redirect again — not a 404 for anyone
      // with the old URL bookmarked.
      path: '/services',
      redirect: '/orchestration/per-node',
      meta: { admin: true },
    },
    {
      // GH#8996 / #10488 Workstream A: Shared chat links — migrated from the
      // user frontend. Operator cross-user view of all active shared links.
      path: '/shared-links',
      name: 'shared-links',
      component: () => import('@/views/SharedLinksView.vue'),
      meta: { title: 'Shared Chat Links', admin: true }
    },
    {
      path: '/deployments/:tab?',
      name: 'deployments',
      component: () => import('@/views/DeploymentsView.vue'),
      meta: { title: 'Deployments', admin: true },
      beforeEnter: (to) => {
        if (!to.params.tab) {
          return { name: 'deployments', params: { tab: 'standard' }, replace: true }
        }
      },
    },
    {
      // Issue #15225: /backups/replications is a static path so vue-router
      // ranks it above the dynamic /backups/:tab? below, redirecting before
      // BackupsView (which no longer has a replications tab) would match.
      path: '/backups/replications',
      redirect: '/orchestration/replication',
      meta: { admin: true },
    },
    {
      // Issue #15225: the replications tab is gone, so BackupsView no
      // longer branches on a :tab param — :tab? is kept only so an old
      // bookmarked /backups/backups link still resolves instead of 404ing.
      path: '/backups/:tab?',
      name: 'backups',
      component: () => import('@/views/BackupsView.vue'),
      meta: { title: 'Backups', admin: true },
    },
    {
      // Issue #15225: replication consolidated into the Orchestration
      // 'replication' tab — every ReplicationView.vue capability (list,
      // create, start, stop, verify-sync, promote) is mounted there.
      path: '/replications',
      redirect: '/orchestration/replication',
      meta: { admin: true },
    },
    {
      path: '/maintenance',
      name: 'maintenance',
      component: () => import('@/views/MaintenanceView.vue'),
      meta: { title: 'Maintenance', admin: true },
      children: [
        // Issue #840, #1230: Updates tabs — moved from standalone /updates into maintenance
        {
          path: 'updates',
          name: 'maintenance-updates',
          redirect: { name: 'maintenance-updates-tab', params: { tab: 'system' } },
          meta: { admin: true },
        },
        {
          path: 'updates/:tab',
          name: 'maintenance-updates-tab',
          component: () => import('@/views/UpdatesView.vue'),
          meta: { title: 'Updates', parent: 'maintenance', admin: true }
        },
      ]
    },
    {
      // Issue #741: Code sync — backwards compat redirect
      path: '/code-sync',
      redirect: '/maintenance/updates/code-sync',
      meta: { admin: true },
    },
    {
      // Issue #760: Agent management - local + external agents
      path: '/agents/:tab?',
      name: 'agents',
      component: () => import('@/views/AgentsView.vue'),
      meta: { title: 'Agents', admin: true },
      beforeEnter: (to) => {
        if (!to.params.tab) {
          return { name: 'agents', params: { tab: 'local-agents' }, replace: true }
        }
      },
    },
    {
      path: '/agent-config',
      redirect: '/agents/local-agents',
      meta: { admin: true },
    },
    {
      // Issue #786: Infrastructure moved to Fleet Overview infrastructure tab
      path: '/infrastructure',
      redirect: '/fleet/infrastructure',
      meta: { admin: true },
    },
    {
      path: '/settings',
      name: 'settings',
      component: () => import('@/views/SettingsView.vue'),
      meta: { title: 'Settings', admin: true },
      children: [
        {
          path: '',
          name: 'settings-default',
          redirect: '/settings/general',
          meta: { admin: true },
        },
        {
          path: 'general',
          name: 'settings-general',
          component: () => import('@/views/settings/GeneralSettings.vue'),
          meta: { title: 'General Settings', parent: 'settings', admin: true }
        },
        {
          // Issue #11368: infrastructure settings consolidated into the canonical
          // /roles view; redirect preserves old bookmarks.
          path: 'infrastructure',
          redirect: '/roles',
          meta: { title: 'Infrastructure', parent: 'settings', admin: true }
        },
        {
          // Issue #737: Consolidated to Fleet Overview - redirect for backwards compatibility
          path: 'nodes',
          name: 'settings-nodes',
          redirect: '/',
          meta: { title: 'Nodes Management', parent: 'settings', admin: true }
        },
        {
          path: 'monitoring',
          name: 'settings-monitoring',
          component: () => import('@/views/settings/MonitoringSettings.vue'),
          meta: { title: 'Monitoring Settings', parent: 'settings', admin: true }
        },
        {
          path: 'notifications',
          name: 'settings-notifications',
          component: () => import('@/views/settings/NotificationsSettings.vue'),
          meta: { title: 'Notifications', parent: 'settings', admin: true }
        },
        {
          path: 'api',
          name: 'settings-api',
          component: () => import('@/views/settings/APISettings.vue'),
          meta: { title: 'API Settings', parent: 'settings', admin: true }
        },
        {
          path: 'backend',
          name: 'settings-backend',
          component: () => import('@/views/settings/BackendSettings.vue'),
          meta: { title: 'Backend Settings', parent: 'settings', admin: true }
        },
        {
          // Issue #576: Security settings for MFA and API Keys
          path: 'security',
          name: 'settings-security',
          component: () => import('@/views/settings/SecuritySettings.vue'),
          meta: { title: 'Security', parent: 'settings', admin: true }
        },
        // Admin settings (migrated from main AutoBot frontend - Issue #729)
        {
          path: 'admin/users',
          name: 'settings-admin-users',
          component: () => import('@/views/settings/admin/UserManagementSettings.vue'),
          meta: { title: 'User Management', parent: 'settings', admin: true }
        },
        {
          path: 'admin/cache',
          name: 'settings-admin-cache',
          component: () => import('@/views/settings/admin/CacheSettings.vue'),
          meta: { title: 'Cache Settings', parent: 'settings', admin: true }
        },
        {
          path: 'admin/prompts',
          name: 'settings-admin-prompts',
          component: () => import('@/views/settings/admin/PromptsSettings.vue'),
          meta: { title: 'Prompts', parent: 'settings', admin: true }
        },
        {
          // Issue #964: Personality profile management
          path: 'admin/personality',
          name: 'settings-admin-personality',
          component: () => import('@/views/settings/admin/PersonalitySettings.vue'),
          meta: { title: 'Personality', parent: 'settings', admin: true }
        },
        {
          // Issue #1417: System Secrets Management
          path: 'admin/secrets',
          name: 'settings-admin-secrets',
          component: () => import('@/views/settings/admin/SecretsSettings.vue'),
          meta: { title: 'System Secrets', parent: 'settings', admin: true }
        },
        {
          path: 'admin/log-forwarding',
          name: 'settings-admin-log-forwarding',
          component: () => import('@/views/settings/admin/LogForwardingSettings.vue'),
          meta: { title: 'Log Forwarding', parent: 'settings', admin: true }
        },
        {
          path: 'admin/web-research',
          name: 'settings-admin-web-research',
          component: () => import('@/views/settings/admin/WebResearchSettings.vue'),
          meta: { title: 'Web Research', parent: 'settings', admin: true }
        },
        {
          // #20605: theme packages on the main backend; moved from the main app's /slm/themes
          path: 'admin/themes',
          name: 'settings-admin-themes',
          component: () => import('@/views/settings/admin/ThemeManagerSettings.vue'),
          meta: { title: 'Themes', parent: 'settings', admin: true }
        },
        {
          // Consolidated to Fleet Overview /fleet/npu Worker Registry sub-tab
          path: 'admin/npu-workers',
          name: 'settings-admin-npu-workers',
          redirect: '/fleet/npu',
          meta: { title: 'NPU Workers', parent: 'settings', admin: true }
        },
        {
          // Issue #839: Config Defaults management
          path: 'admin/config-defaults',
          name: 'settings-admin-config-defaults',
          component: () => import('@/views/settings/admin/ConfigDefaultsSettings.vue'),
          meta: { title: 'Config Defaults', parent: 'settings', admin: true }
        },
        {
          // #17814: external MCP servers, moved from the main app
          path: 'admin/mcp-servers',
          name: 'settings-admin-mcp-servers',
          component: () => import('@/views/settings/admin/McpServersSettings.vue'),
          meta: { title: 'MCP Servers', parent: 'settings', admin: true }
        },
        {
          // #17815: model price table, moved from the main app
          path: 'admin/pricing',
          name: 'settings-admin-pricing',
          component: () => import('@/views/settings/admin/PricingSettings.vue'),
          meta: { title: 'Model Pricing', parent: 'settings', admin: true }
        },
        {
          // #17815: sandbox file inspector, moved from the main app
          path: 'admin/sandbox',
          name: 'settings-admin-sandbox',
          component: () => import('@/views/settings/admin/SandboxFilesSettings.vue'),
          meta: { title: 'Sandbox', parent: 'settings', admin: true }
        },
        ...platformSwitchRoutes,
        {
          // Issue #2371: LLM configuration moved from main frontend to SLM admin
          path: 'admin/llm',
          name: 'settings-admin-llm',
          component: () => import('@/views/settings/admin/LLMSettings.vue'),
          meta: { title: 'LLM Configuration', parent: 'settings', admin: true }
        },
        {
          // #23316: TTS worker settings (the audio watermark switch)
          path: 'admin/tts-worker',
          name: 'settings-admin-tts-worker',
          component: () => import('@/views/settings/admin/TtsWorkerSettings.vue'),
          meta: { title: 'TTS Worker', parent: 'settings', admin: true }
        },
        {
          // GH#8998 / #10488: LLM fallback monitoring moved from user frontend to SLM admin
          path: 'admin/llm-fallbacks',
          name: 'settings-admin-llm-fallbacks',
          component: () => import('@/views/settings/admin/LLMFallbacksView.vue'),
          meta: { title: 'LLM Fallbacks', parent: 'settings', admin: true }
        },
        {
          // #10488 Workstream A: read-only budget policy audit (operator oversight)
          path: 'admin/budget-audit',
          name: 'settings-admin-budget-audit',
          component: () => import('@/views/settings/admin/BudgetAuditView.vue'),
          meta: { title: 'Budget Audit', parent: 'settings', admin: true }
        },
        {
          // MVA-1735: SSO/OIDC provider configuration
          path: 'admin/sso',
          name: 'settings-admin-sso',
          component: () => import('@/views/settings/admin/SSOSettings.vue'),
          meta: { title: 'SSO / OIDC', parent: 'settings', admin: true }
        },
        {
          // Issue #17040: Data hygiene -- orphan-storage preview (proposes
          // cleanup via POST /approval-gates, never deletes directly),
          // orphan-resource repair, and the audit trail both leave.
          path: 'admin/data-hygiene',
          name: 'settings-admin-data-hygiene',
          component: () => import('@/views/settings/admin/DataHygieneView.vue'),
          meta: { title: 'Data Hygiene', parent: 'settings', admin: true }
        },
        {
          // Issue #11129 P2: Company OS project disposal policy (SLM operator panel)
          path: 'disposal-policy',
          name: 'settings-disposal-policy',
          component: () => import('@/views/settings/DisposalPolicySettings.vue'),
          meta: { title: 'Disposal Policy', parent: 'settings', admin: true }
        },
        {
          // #19802: the AutoBot config blob (GET/POST /api/settings/), one form section per section
          path: 'admin/autobot-config',
          name: 'settings-admin-autobot-config',
          component: () => import('@/views/settings/admin/AutobotConfigSettings.vue'),
          meta: { title: 'AutoBot Config', parent: 'settings', admin: true }
        },
        {
          // #20465: chat approval settings (relaxed categories, attachment auto-approve), admin only
          path: 'admin/chat-approval',
          name: 'settings-admin-chat-approval',
          component: () => import('@/views/settings/admin/ChatApprovalSettings.vue'),
          meta: { title: 'Chat Approvals', parent: 'settings', admin: true }
        },
        {
          // Issue #11271 P3: Company OS findings policy (SLM operator panel)
          path: 'findings-policy',
          name: 'settings-findings-policy',
          component: () => import('@/views/settings/FindingsPolicySettings.vue'),
          meta: { title: 'Findings Policy', parent: 'settings', admin: true }
        },
      ]
    },
    {
      path: '/monitoring',
      name: 'monitoring',
      component: () => import('@/views/MonitoringView.vue'),
      meta: { title: 'Monitoring', admin: true },
      children: monitoringChildren,
    },
    {
      // Issue #838: Service Orchestration management
      // Issue #924: tab subroutes via :tab? param
      path: '/orchestration/:tab?',
      name: 'orchestration',
      component: () => import('@/views/OrchestrationView.vue'),
      meta: { title: 'Orchestration', admin: true },
      beforeEnter: (to) => {
        if (!to.params.tab) {
          return { name: 'orchestration', params: { tab: 'per-node' }, replace: true }
        }
      },
    },
    {
      // Issue #841/#1129: Role Registry — standalone CRUD view (wired via #4706)
      path: '/roles',
      name: 'roles',
      component: () => import('@/views/RolesView.vue'),
      meta: { title: 'Role Registry', admin: true }
    },
    {
      // Issue #731: Skills system management
      path: '/skills/:tab?',
      name: 'skills',
      component: () => import('@/views/SkillsView.vue'),
      meta: { title: 'Skills', admin: true },
      beforeEnter: (to) => {
        if (!to.params.tab) {
          return { name: 'skills', params: { tab: 'active' }, replace: true }
        }
      },
    },
    {
      // Issue #963: External agents moved to /agents/external-agents
      path: '/external-agents',
      redirect: '/agents/external-agents',
      meta: { admin: true },
    },
    {
      path: '/security/:tab?',
      name: 'security',
      component: () => import('@/views/SecurityView.vue'),
      meta: { title: 'Security Analytics', admin: true },
      beforeEnter: (to) => {
        if (!to.params.tab) {
          return { name: 'security', params: { tab: 'overview' }, replace: true }
        }
      },
    },
    {
      path: '/tools',
      name: 'tools',
      component: () => import('@/views/tools/ToolsLayout.vue'),
      meta: { title: 'Tools', admin: true },
      children: [
        {
          path: '',
          name: 'tools-default',
          redirect: '/tools/fleet',
          meta: { admin: true },
        },
        {
          path: 'fleet',
          name: 'tools-fleet',
          component: () => import('@/views/ToolsView.vue'),
          meta: { title: 'Fleet Tools', parent: 'tools', admin: true }
        },
        // Migrated from main AutoBot frontend - Issue #729
        {
          path: 'terminal',
          name: 'tools-terminal',
          component: () => import('@/views/tools/admin/TerminalTool.vue'),
          meta: { title: 'Terminal', parent: 'tools', admin: true }
        },
        {
          path: 'files',
          name: 'tools-files',
          component: () => import('@/views/tools/admin/FileBrowserTool.vue'),
          meta: { title: 'File Browser', parent: 'tools', admin: true }
        },
        {
          path: 'browser',
          name: 'tools-browser',
          component: () => import('@/views/tools/admin/BrowserTool.vue'),
          meta: { title: 'Browser', parent: 'tools', admin: true }
        },
        {
          path: 'novnc',
          name: 'tools-novnc',
          component: () => import('@/views/tools/admin/NoVNCTool.vue'),
          meta: { title: 'noVNC', parent: 'tools', admin: true }
        },
        {
          path: 'advanced-control',
          name: 'tools-advanced-control',
          component: () => import('@/views/tools/admin/AdvancedControlTool.vue'),
          meta: { title: 'Advanced Control', parent: 'tools', admin: true }
        },
        {
          path: 'voice',
          name: 'tools-voice',
          component: () => import('@/views/tools/admin/VoiceTool.vue'),
          meta: { title: 'Voice', parent: 'tools', admin: true }
        },
        {
          path: 'mcp',
          name: 'tools-mcp',
          component: () => import('@/views/tools/admin/MCPTool.vue'),
          meta: { title: 'MCP Registry', parent: 'tools', admin: true }
        },
        {
          path: 'agents',
          name: 'tools-agents',
          component: () => import('@/views/tools/admin/AgentsTool.vue'),
          meta: { title: 'Agents', parent: 'tools', admin: true }
        },
        {
          path: 'vision',
          name: 'tools-vision',
          component: () => import('@/views/tools/MovedToUserApp.vue'), // #20644: moved to the user app
          props: { screen: 'vision' },
          meta: { title: 'Vision', parent: 'tools', admin: true }
        },
        {
          path: 'batch',
          name: 'tools-batch',
          component: () => import('@/views/tools/MovedToUserApp.vue'), // #20644: moved to the user app
          props: { screen: 'batch' },
          meta: { title: 'Batch Processing', parent: 'tools', admin: true }
        },
      ]
    },
  ]
})

// Authentication guard with admin role enforcement (Issue #729)
// Issue #2676: Migrated from next() callback to return-value pattern (vue-router v5)
router.beforeEach(async (to, _from) => {
  const authStore = useAuthStore()

  // Public routes don't need auth (requiresAuth: false)
  if (to.meta.requiresAuth === false) {
    // An admin already signed in goes home. A non-admin stays here: home would send
    // them straight back (#20631).
    if (authStore.isAuthenticated && authStore.isAdmin && to.name === 'login') {
      return { name: 'fleet' }
    }
    return
  }

  // Check if authenticated
  if (!authStore.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }

  // Verify token is still valid
  const isValid = await authStore.checkAuth()
  if (!isValid) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }

  // Check admin routes require admin role (Issue #729). #20631: the whole console is
  // admin only, so the one place left to send anyone else is the sign-in page.
  if (to.meta.admin && !authStore.isAdmin) {
    return { name: 'login', query: { error: 'admin_only' } }
  }

  // First-run wizard redirect (Issue #1294)
  // Check once per session if the setup wizard has been completed
  if (!wizardCheckDone && to.name !== 'setup') {
    wizardCheckDone = true
    try {
      // slmApiClient injects the SLM bearer token and resolves the base URL
      // via getSlmApiBase(); single attempt (maxRetries: 1) so a first-run
      // navigation is not delayed by GET retry/backoff on a missing endpoint.
      const data = await slmApiClient.get<{ completed?: boolean }>(
        '/setup/status',
        { maxRetries: 1 }
      )
      if (!data.completed) {
        return { name: 'setup' }
      }
    } catch {
      // If setup endpoint fails, skip redirect (endpoint may not exist)
    }
  }

  // Continue navigation (returning undefined allows navigation to proceed)
})

// Update document title on navigation
router.afterEach((to) => {
  document.title = `${to.meta.title || 'SLM Admin'} - Service Lifecycle Manager`
})

export default router
