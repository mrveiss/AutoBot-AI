// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Navigation Items — Single Source of Truth
 *
 * Extracted from App.vue (#6499) so it can be unit-tested for coverage
 * against the router. Every top-level `requiresAuth: true` route in
 * `router/index.ts` MUST appear here unless it carries `hideInNav: true`
 * on its route meta or is in the test allowlist.
 *
 * GH#8748: consolidated from 17+ items to ≤7 primary items (Miller's Law).
 * Secondary items moved to profileMenuItems / adminMenuItems and surfaced
 * from the profile dropdown rather than the primary nav rail.
 *
 * @see src/__tests__/nav-items-coverage.test.ts
 */

import { getSLMAdminUrl } from '@/config/ssot-config';
import { mayReviewOrgConversations } from '@/constants/roles';
import { ICONS } from '@/components/ui/Icon.vue';

// iconRule is typed as a literal union to satisfy SVG fill-rule / clip-rule prop types (#4699)
export type SvgFillRule = 'evenodd' | 'nonzero' | 'inherit';

export interface NavItem {
  to: string;
  labelKey: string;
  icon?: string;
  iconPaths?: string[];
  iconRule?: SvgFillRule;
  iconStroke?: boolean;
  /**
   * viewBox for this item's icon path. GH#12729: nav icons are a mix of
   * Heroicons' 24-grid and 20-grid sets, whose path coordinates differ. App.vue
   * used to render every one in a hardcoded `0 0 20 20`, so 24-grid glyphs ran
   * past the box and clipped (e.g. nav.home reaching y=21.29). Set this to
   * `'0 0 24 24'` on 24-grid paths; omit it for 20-grid ones.
   */
  iconViewBox?: string;
  /**
   * Gate this item behind `VITE_FEATURE_<featureFlag.toUpperCase()>`.
   * The flag is a UX visibility toggle only — never a security boundary
   * (route/API access is enforced server-side via RBAC). Explicit
   * `'true'` shows, explicit `'false'` hides; when the env var is unset the
   * item falls back to `featureDefaultVisible` (see below).
   */
  featureFlag?: string;
  /**
   * Visibility when the feature flag's env var is UNSET (fail-safe default).
   * Shipped features should set `true` (fail-open — stay visible even if the
   * flag never reaches the build); experimental/preview features omit it so
   * they fail closed (hidden until explicitly enabled). Default: `false`.
   */
  featureDefaultVisible?: boolean;
  /**
   * i18n keys of extra search words for the command palette (#17561). Each
   * key translates to space-separated words, so "visitors" finds Analytics
   * even though the label never says it.
   */
  keywords?: string[];
  /**
   * Advanced-only (#18240): hidden in the Minimal interface mode, shown in Full.
   * Top-nav links are filtered in script (the overflow measurement counts
   * DOM items, so a CSS-hidden link would be counted but invisible); other
   * chrome carries the `.adv` class (assets/css/components.css).
   */
  adv?: boolean;
  /** Always lives in the header's "More" menu, never on the link rail (#18240). */
  overflow?: boolean;
}

/**
 * An icon-only control in the header's right-hand cluster (#18240). The
 * accessible name (`ariaKey`) and the tooltip (`tipKey`) are i18n keys; an
 * entry with `href` is an external destination opened in a new tab instead of
 * a router route. `requires` gates it on what the user store says of the role.
 */
export interface NavIconItem extends Omit<NavItem, 'to'> {
  to?: string;
  href?: () => string;
  ariaKey: string;
  tipKey: string;
  requires?: 'admin';
  /** Renders after the Minimal/Full toggle rather than before it. */
  afterToggle?: boolean;
  /** A count shown on the icon while above zero; the cluster maps the source to its number (#20917). */
  badgeSource?: 'approvals';
}

/**
 * Returns items whose featureFlag (if any) resolves to visible in the given
 * env object. Resolution per item: no flag → always visible; flag `'true'` →
 * visible; flag `'false'` → hidden; flag unset → `featureDefaultVisible`
 * (fail-safe, default hidden). Pass `import.meta.env` in production; pass a
 * plain object in tests.
 */
export function filterByFeatureFlag(
  items: NavItem[],
  env: Record<string, string | boolean | undefined> = import.meta.env,
): NavItem[] {
  return items.filter((item) => {
    if (!item.featureFlag) return true;
    const value = env[`VITE_FEATURE_${item.featureFlag.toUpperCase()}`];
    if (value === 'true') return true;
    if (value === 'false') return false;
    return item.featureDefaultVisible ?? false;
  });
}

// ─── Primary nav (≤7 items for non-admin users at 1440 px) ───────────────────
// Data-driven navigation items: single source of truth for desktop + mobile nav
export const navItems: NavItem[] = [
  { to: '/home', labelKey: 'nav.home', iconPaths: [ICONS.home], iconViewBox: '0 0 24 24', iconStroke: true },
  { to: '/chat', labelKey: 'nav.chat', icon: 'M18 10c0 3.866-3.582 7-8 7a8.841 8.841 0 01-4.083-.98L2 17l1.338-3.123C2.493 12.767 2 11.434 2 10c0-3.866 3.582-7 8-7s8 3.134 8 7zM7 9H5v2h2V9zm8 0h-2v2h2V9zM9 9h2v2H9V9z', iconRule: 'evenodd' },
  // GH#8757: AI Documents and the Transcriber moved into the Knowledge sidebar
  // (BROWSE group) — see KnowledgeView.vue. Routes live under /knowledge/* now;
  // legacy /documents and /transcriber paths redirect there (router/index.ts).
  { to: '/knowledge', labelKey: 'nav.knowledge', keywords: ['nav.keywords.knowledge'], icon: 'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z', iconViewBox: '0 0 24 24' },
  // Company OS (LLC) — kept high in the order so it stays in the primary nav rail,
  // not pushed into the overflow menu (a major feature must be directly reachable).
  { to: '/llc/select-company', labelKey: 'nav.companyOs', keywords: ['nav.keywords.companyOs'], icon: 'M19 21V5a2 2 0 00-2-2H7a2 2 0 00-2 2v16m14 0h2m-2 0h-5m-9 0H3m2 0h5M9 7h1m-1 4h1m4-4h1m-1 4h1m-5 10v-5a1 1 0 011-1h2a1 1 0 011 1v5m-4 0h4', iconViewBox: '0 0 24 24', iconStroke: true },
  { to: '/automation', labelKey: 'nav.automation', adv: true, overflow: true, keywords: ['nav.keywords.automation'], icon: 'M11.3 1.046A1 1 0 0112 2v5h4a1 1 0 01.82 1.573l-7 10A1 1 0 018 18v-5H4a1 1 0 01-.82-1.573l7-10a1 1 0 011.12-.38z', iconRule: 'evenodd' },
  { to: '/analytics', labelKey: 'nav.analytics', adv: true, keywords: ['nav.keywords.analytics'], iconPaths: ['M2 10a8 8 0 018-8v8h8a8 8 0 11-16 0z', 'M12 2.252A8.014 8.014 0 0117.748 8H12V2.252z'] },
  // Agents nav entry removed (TASK 1c): /agents/registry duplicates SLM Admin's
  // /slm/agents/local-agents. Route is kept in router/index.ts for deep links.
  // GH#8748: LLC views consolidated to one "Company OS" entry (was 5 separate items)
  // GH#9627: entry point is the company selector; LLC sub-views are reached via the
  // contextual LLC sidebar once a company is selected. (Entry moved up — see above.)
  // Issue #9890: Vision Automation is reachable via Workflow Builder sidebar + direct route.
  // It is NOT in the primary nav rail. To gate a future entry, add a `featureFlag`
  // (and `featureDefaultVisible: true` only if it should ship visible by default).
  // #9984 re-wired filterByFeatureFlag into both desktop and mobile nav in App.vue.
];

// ─── Profile/settings menu items (GH#8748) ───────────────────────────────────
// Shown in the profile dropdown — not in the primary nav rail.
// Routes must carry hideInNav: true in router/index.ts.
export const profileMenuItems: NavItem[] = [
  // MVA-360: Live Canvas — experimental, gated by VITE_FEATURE_CANVAS (GH#8758).
  // Fails CLOSED (hidden) unless the env var is explicitly 'true'.
  { to: '/canvas', labelKey: 'nav.canvas', icon: 'M3 3h7v7H3V3zm0 11h7v7H3v-7zm11-11h7v7h-7V3zm0 11h7v7h-7v-7z', iconViewBox: '0 0 24 24', iconStroke: true, featureFlag: 'canvas' },
  // #20644: Batch Processing and Vision moved here from the SLM console; any signed-in user's work.
  { to: '/batch', labelKey: 'nav.batchJobs', keywords: ['nav.keywords.batchJobs'], icon: 'M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10', iconViewBox: '0 0 24 24', iconStroke: true },
  { to: '/vision', labelKey: 'nav.vision', keywords: ['nav.keywords.vision'], iconPaths: ['M15 12a3 3 0 11-6 0 3 3 0 016 0z', 'M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z'], iconViewBox: '0 0 24 24', iconStroke: true },
];

// ─── Header icon cluster (#18240) ────────────────────────────────────────────
// Icon-only controls right of the primary links: Secrets and Preferences moved
// here from the profile menu, Platform admin replaces the SLM text link.
// Preferences draws Icon.vue's cog -- the one icon for every settings control;
// the old rays read as a light/dark switch (design doc #18238). The
// Plugins entry is gone on purpose -- plugins live in the SLM console's own
// nav (see INTENTIONALLY_HIDDEN in nav-items-coverage.test.ts). Routes of the
// internal entries must carry hideInNav: true in router/index.ts.
export const navIconItems: NavIconItem[] = [
  // #20917: what is waiting for the person to decide, from any page; the badge is the count.
  { to: '/approvals', labelKey: 'nav.approvals.aria', ariaKey: 'nav.approvals.aria', tipKey: 'nav.approvals.tip', badgeSource: 'approvals', keywords: ['nav.keywords.approvals'], iconPaths: ['M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z'], iconViewBox: '0 0 24 24', iconStroke: true },
  { to: '/secrets', labelKey: 'nav.secrets', ariaKey: 'nav.secrets', tipKey: 'nav.vaultTip', adv: true, keywords: ['nav.keywords.vault'], iconPaths: ['M4 12a4 4 0 108 0 4 4 0 00-8 0z', 'M12 12h9M18 12v3M21 12v2'], iconViewBox: '0 0 24 24', iconStroke: true },
  { to: '/preferences', labelKey: 'nav.preferences', ariaKey: 'nav.preferences', tipKey: 'nav.preferencesTip', keywords: ['nav.keywords.preferences'], iconPaths: [ICONS.cog], iconViewBox: '0 0 24 24', iconStroke: true },
  // Platform admin: the SLM console, in a new tab. Admins only, as the SLM itself is (#20631);
  // the operator role holds service.management and is still refused there.
  { href: getSLMAdminUrl, labelKey: 'nav.platformAdmin', ariaKey: 'nav.platformAdminAria', tipKey: 'nav.platformAdminTip', adv: true, requires: 'admin', afterToggle: true, iconPaths: ['M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6z', 'M9 12l2 2 4-4'], iconViewBox: '0 0 24 24', iconStroke: true },
];

// ─── Admin-only menu items (GH#8748) ─────────────────────────────────────────
// Shown in an "Admin" section of the profile dropdown — not in the primary nav.
// Routes must carry hideInNav: true in router/index.ts.
export const adminMenuItems: NavItem[] = [
  // Issue #1440: AutoResearch experiment dashboard
  { to: '/experiments', labelKey: 'nav.experiments', icon: 'M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 117.072 0l-.548.547A3.374 3.374 0 0014 18.469V19a2 2 0 11-4 0v-.531c0-.895-.356-1.754-.988-2.386l-.548-.547z', iconViewBox: '0 0 24 24' },
  // Issue #6590/#10488: Virtual LLM API keys relocated under the Secrets section (/secrets/llm-keys)
  // Issue #7773: Sandbox file inspector
  { to: '/admin/sandbox', labelKey: 'nav.adminSandbox', icon: 'M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z', iconViewBox: '0 0 24 24', iconStroke: true },
  // Issue #7513: Host inventory management
  // GH#6470: Budget policy management
  { to: '/admin/budget-policies', labelKey: 'nav.budgetPolicies', keywords: ['nav.keywords.budgetPolicies'], icon: 'M12 8c-1.657 0-3 .895-3 2s1.343 2 3 2 3 .895 3 2-1.343 2-3 2m0-8c1.11 0 2.08.402 2.599 1M12 8V7m0 1v8m0 0v1m0-1c-1.11 0-2.08-.402-2.599-1M21 12a9 9 0 11-18 0 9 9 0 0118 0z', iconViewBox: '0 0 24 24', iconStroke: true },
  // Issue #10932: System Health panel — CONTENT_REACH probe
  { to: '/admin/system-health', labelKey: 'nav.systemHealth', keywords: ['nav.keywords.systemHealth'], icon: 'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z', iconViewBox: '0 0 24 24', iconStroke: true },
  // Issue #11996 (#11994): Provider-fallback observability panel
  { to: '/admin/provider-fallback', labelKey: 'nav.providerFallback', icon: 'M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4', iconViewBox: '0 0 24 24', iconStroke: true },
  // Issue #12162 (#12102/#11506 T1 Stage 1): Advanced Control — takeover approval queue
  { to: '/admin/advanced-control', labelKey: 'nav.advancedControl', icon: 'M7 11.5V14m0-2.5v-6a1.5 1.5 0 113 0m-3 6a1.5 1.5 0 00-3 0v2a7.5 7.5 0 0015 0v-5a1.5 1.5 0 00-3 0m-6-3V11m0-5.5v-1a1.5 1.5 0 013 0v1m0 0V11m0-5.5a1.5 1.5 0 013 0v3m0 0V11', iconStroke: true },
  // Issue #16825, #16933: live model pricing admin panel -- shipped with
  // hideInNav: true but no adminMenuItems entry, so it was unreachable
  // except by typing the URL directly.
  { to: '/admin/pricing', labelKey: 'nav.adminPricing', icon: 'M12 6v12m-3-2.818l.879.659c1.171.879 3.07.879 4.242 0 1.172-.879 1.172-2.303 0-3.182C13.536 12.219 12.768 12 12 12c-.725 0-1.45-.22-2.003-.659-1.106-.879-1.106-2.303 0-3.182s2.9-.879 4.006 0l.415.33M21 12a9 9 0 11-18 0 9 9 0 0118 0z', iconViewBox: '0 0 24 24', iconStroke: true },
  // Issue #16825, #16933: external MCP server admin panel -- same gap as
  // the pricing panel above, same fix.
  { to: '/admin/mcp-servers', labelKey: 'nav.adminMcpServers', icon: 'M21.75 17.25v-.228a4.5 4.5 0 00-.12-1.03l-2.268-9.64a3.375 3.375 0 00-3.285-2.602H7.923a3.375 3.375 0 00-3.285 2.602l-2.268 9.64a4.5 4.5 0 00-.12 1.03v.228m19.5 0a3 3 0 01-3 3H5.25a3 3 0 01-3-3m19.5 0a3 3 0 00-3-3H5.25a3 3 0 00-3 3', iconViewBox: '0 0 24 24', iconStroke: true },
  // Issue #16825: permission scopes -- a "coming in a later release" panel, not a working
  // feature yet, unlike the two entries above.
  // Issue #17832: org conversation review -- the server gates and audits; this entry is presentation only.
  { to: '/admin/conversations', labelKey: 'nav.adminConversations', icon: 'M8 10h.01M12 10h.01M16 10h.01M9 16H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-5l-5 5v-5z', iconViewBox: '0 0 24 24', iconStroke: true },
  // Issue #20567: propose the decided install cleanups -- the server gates and audits; this entry is presentation only.
  { to: '/admin/cleanup-proposals', labelKey: 'nav.adminCleanupProposals', icon: 'M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16', iconViewBox: '0 0 24 24', iconStroke: true },
  { to: '/admin/permission-scopes', labelKey: 'nav.adminPermissionScopes', icon: 'M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z', iconViewBox: '0 0 24 24', iconStroke: true },
];

/**
 * The admin-menu entries a user is offered: all of them for an administrator, the conversation review
 * alone for an `org_admin` (#17832), none otherwise. Presentation only; the server decides.
 */
export function adminMenuItemsFor(isAdmin: boolean, role?: string | null): NavItem[] {
  if (isAdmin) return adminMenuItems;
  if (!mayReviewOrgConversations(role)) return [];
  return adminMenuItems.filter((item) => item.to === '/admin/conversations');
}

/**
 * Every destination the command palette offers (#17561): the primary nav,
 * the profile menu and — for admins — the admin menu, feature-flag filtered.
 * The palette has no navigation list of its own; this registry is the source.
 */
export function paletteNavItems(
  isAdmin: boolean,
  env: Record<string, string | boolean | undefined> = import.meta.env,
  role?: string | null,
): NavItem[] {
  const iconRoutes = navIconItems.filter((item): item is NavIconItem & { to: string } => !!item.to);
  const items = [...navItems, ...iconRoutes, ...profileMenuItems, ...adminMenuItemsFor(isAdmin, role)];
  return filterByFeatureFlag(items, env);
}
