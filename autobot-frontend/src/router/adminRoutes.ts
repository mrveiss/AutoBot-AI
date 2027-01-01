// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The main app's admin-gated /admin section (#19833).
 *
 * `/admin` is a parent record rendering AdminLayout; the 9 admin routes of this
 * app are its children with their paths unchanged, so every old URL still
 * resolves to the same component. The parent carries the one section
 * marker the router guard checks, which also covers a session restored
 * from the backend. The children may move to domain paths later (#17814). The
 * SLM console keeps its own frontend; none of its screens are listed here.
 * Split out of router/index.ts, which is at its size ceiling, as the place
 * admin routes are added; index.ts only spreads `adminRoutes` and calls
 * `resolveAdminPermissionRedirect` from its guard.
 */
import i18n from '@/i18n'
import { mayReviewOrgConversations } from '@/constants/roles'
import type { RouteLocationNormalized, RouteLocationRaw, RouteRecordRaw } from 'vue-router'

/**
 * What opens the /admin section: an administrative role, the same `meta.admin`
 * check every child route carries and the `isAdmin` store flag the router guard
 * reads (#20631). `service.management` is held by the operator role and no
 * longer opens the section. The section marker is a distinct meta key so only
 * the parent record is checked here and other admin routes keep the guard's
 * own /home redirect.
 */
export const ADMIN_SECTION_REQUIRED = 'admin'

/** Auth facts the admin gate reads, as exposed by `useUserStore()`. */
export interface AdminAccessState {
  isAuthenticated: boolean
  isAdmin: boolean
  currentUser?: { role?: string | null } | null
}

/**
 * Admin-only child meta: the fields every child repeats. `titleKey` is an i18n key; `title` resolves it
 * when read (document title, breadcrumbs), so a locale change is picked up without rebuilding the routes.
 */
const adminMeta = (titleKey: string, extra: Record<string, unknown> = {}) => ({
  titleKey,
  get title(): string {
    return i18n.global.t(titleKey)
  },
  hideInNav: true,
  requiresAuth: true,
  admin: true,
  ...extra,
})

export const adminChildren: RouteRecordRaw[] = [
  { path: '', redirect: { name: 'admin-users' } },
  {
    path: 'users', // Issue #1801: Admin User Management
    name: 'admin-users',
    component: () => import('@/views/AdminUsersView.vue'),
    meta: adminMeta('admin.routes.users', {
      icon: 'fas fa-users',
      description: 'Manage users, roles, and account status',
      hideInNav: false,
    }),
  },
  {
    path: 'sandbox', // Issue #7773: Sandbox file inspector
    name: 'admin-sandbox',
    component: () => import('@/views/AdminSandboxView.vue'),
    meta: adminMeta('admin.routes.sandbox', { description: 'Browse code-execution sandbox files' }),
  },
  {
    path: 'advanced-control', // Issue #12162: takeover approval queue
    name: 'admin-advanced-control',
    component: () => import('@/views/AdvancedControlView.vue'),
    meta: adminMeta('admin.routes.advancedControl', {
      description: 'Takeover approval queue, streaming, and monitoring',
    }),
  },
  {
    path: 'budget-policies', // GH#6470: Budget policy management
    name: 'budget-policies',
    component: () => import('@/views/BudgetPolicies.vue'),
    meta: adminMeta('admin.routes.budgetPolicies', {
      description: 'Manage agent spend thresholds and auto-pause rules',
    }),
  },
  {
    path: 'system-health', // Issue #10932: CONTENT_REACH probe
    name: 'admin-system-health',
    component: () => import('@/views/SystemHealthView.vue'),
    meta: adminMeta('admin.routes.systemHealth'),
  },
  {
    path: 'provider-fallback', // Issue #11996: provider-fallback observability
    name: 'admin-provider-fallback',
    component: () => import('@/views/ProviderFallbackView.vue'),
    meta: adminMeta('admin.routes.providerFallback'),
  },
  {
    path: 'pricing', // Issue #16825: live model-pricing status + override
    name: 'admin-pricing',
    component: () => import('@/views/AdminPricingView.vue'),
    meta: adminMeta('admin.routes.pricing'),
  },
  {
    path: 'mcp-servers', // Issue #16825: external MCP server admin CRUD
    name: 'admin-mcp-servers',
    component: () => import('@/views/AdminMcpServersView.vue'),
    meta: adminMeta('admin.routes.mcpServers'),
  },
  {
    path: 'conversations', // Issue #17832: org-scoped conversation review (server-gated, audited)
    name: 'admin-conversations',
    component: () => import('@/views/AdminConversationsView.vue'),
    meta: adminMeta('admin.routes.conversations', {
      description: 'Review conversations in your organization',
      orgAdmin: true, // the server admits org_admin too, see admitsOrgAdmin
    }),
  },
  {
    path: 'permission-scopes', // Issue #16825: "coming later" panel
    name: 'admin-permission-scopes',
    component: () => import('@/views/AdminPermissionScopesView.vue'),
    meta: adminMeta('admin.routes.permissionScopes'),
  },
  {
    path: 'cleanup-proposals', // Issue #20567: propose the decided install cleanups
    name: 'admin-cleanup-proposals',
    component: () => import('@/views/AdminCleanupProposalsView.vue'),
    meta: adminMeta('admin.routes.cleanupProposals'),
  },
]

export const adminRoutes: RouteRecordRaw[] = [
  {
    path: '/admin',
    name: 'admin',
    component: () => import('@/components/layout/AdminLayout.vue'),
    meta: {
      get title() {
        return i18n.global.t('admin.routes.section')
      },
      hideInNav: true,
      requiresAuth: true,
      admin: true,
      adminSection: true,
    },
    children: adminChildren,
  },
]

/**
 * Whether the signed-in user is an org admin, or an administrator, entering a screen the server opens to
 * `org_admin` as well (`meta.orgAdmin`, #17832). Every other /admin screen stays with administrators.
 */
export function admitsOrgAdmin(to: RouteLocationNormalized, state: AdminAccessState): boolean {
  return to.matched.some((r) => r.meta.orgAdmin === true) && mayReviewOrgConversations(state.currentUser?.role)
}

/**
 * Redirect target for a navigation into a route carrying the /admin section
 * admin role, or `null` when allowed or not an /admin route. Fails closed:
 * while auth is unresolved (no session) it never lets the navigation through,
 * and a signed-in user who is not an admin gets the app's permission-denied
 * page. UI routing only; the backend's own gates remain the authority.
 */
export function resolveAdminPermissionRedirect(
  to: RouteLocationNormalized,
  state: AdminAccessState,
): RouteLocationRaw | null {
  const gated = to.matched.some((r) => r.meta.adminSection === true)
  if (!gated) return null
  if (!state.isAuthenticated) return { name: 'login' }
  if (state.isAdmin || admitsOrgAdmin(to, state)) return null
  return { name: 'permission-denied', query: { required: ADMIN_SECTION_REQUIRED } }
}
