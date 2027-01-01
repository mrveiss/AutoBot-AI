// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * navItems coverage test (#6499)
 *
 * Catches the recurring bug where a new top-level `requiresAuth: true` route
 * is added to `router/index.ts` but the developer forgets to add a matching
 * entry to `App.vue`'s `navItems`, leaving the new view unreachable from the
 * main nav.
 *
 * Pattern recurred twice in past sessions:
 *   - Remote Desktop (#4977 / SlmNoVnc) — added to router, forgotten in nav
 *   - Agent Activity (#5071 / #6451) — same mistake
 *
 * Rule enforced:
 *   For every top-level route with `meta.requiresAuth === true`, there must
 *   be a matching `to:` entry in `navItems` UNLESS the route is in the
 *   explicit `INTENTIONALLY_HIDDEN` allowlist below.
 *
 * Sub-routes (children) are intentionally excluded — only the parent appears
 * in main nav. Redirects and dynamic-param routes (`:sessionId`, `:pathMatch`)
 * are also excluded.
 *
 * #16933: `hideInNav: true` short-circuits the rule above at `isHiddenByMeta`
 * — by design, since that flag means "reached some other way", not "has no
 * way". For most hideInNav routes that other way is real (login, onboarding,
 * an LLC sub-tab, a dev-only page). For `/admin/*` routes specifically it is
 * supposed to mean "listed in `adminMenuItems` instead of the main nav" —
 * every sibling admin route already follows that pattern — but nothing
 * checked it, so the pricing and MCP server pages (#16825, in the SLM since #17815) shipped
 * with the flag and no matching entry, reachable only by typing the URL.
 * The second describe block below is that missing check, scoped to
 * `/admin/*` rather than every hideInNav route, since the wider set has
 * genuine other exposure paths this file was never meant to enumerate.
 */

import { describe, it, expect } from 'vitest'
import type { RouteRecordRaw } from 'vue-router'
import { routes } from '@/router'
import { SLM_REDIRECTS } from '@/router/slmRedirectRoutes'
import { navItems, navIconItems, profileMenuItems, adminMenuItems, filterByFeatureFlag } from '@/config/navItems'

/**
 * Routes that are intentionally NOT in main nav.
 *
 * Each entry MUST include a reason. If you add a new top-level `requiresAuth`
 * route that should not appear in nav, add it here with justification.
 *
 * Prefer `hideInNav: true` on the route's `meta` instead of allowlisting —
 * use this allowlist only for routes that have a different exposure path
 * (footer link, accessed from another view, etc.) without an explicit flag.
 */
const INTENTIONALLY_HIDDEN: Record<string, string> = {
  '/about': 'Reachable via the profile dropdown "About" item (TASK 16), not main nav',
  '/agents': 'Parent shell — redirects to /agents/registry; nav uses the deep-link entry (#6634)',
  '/agents/activity': 'Reached as a tab inside /agents shell (#6634); standalone URL kept for bookmarks',
  '/agents/heartbeat': 'Reached as a tab inside /agents shell (#6634); standalone URL kept for bookmarks',
  '/plugins': 'lives in the SLM console nav (#18240); no user-app nav entry, route kept for deep links',
  '/admin/users': 'Admin-only — surfaced via separate admin entrypoint',
  // /slm/tools/novnc is a redirect to the SLM console since #20605 (pinned in router/__tests__/slmRedirects.test.ts),
  // so it is no longer a route this allowlist covers.
}

/** True if route is hidden from nav by an explicit meta flag. */
function isHiddenByMeta(route: RouteRecordRaw): boolean {
  return route.meta?.hideInNav === true
}

/** True if route requires auth (top-level only). */
function requiresAuth(route: RouteRecordRaw): boolean {
  return route.meta?.requiresAuth === true
}

/** True if route is a redirect (no real component) or dynamic catch-all. */
function isRedirectOrCatchAll(route: RouteRecordRaw): boolean {
  if (route.redirect !== undefined) return true
  if (typeof route.path !== 'string') return false
  // Dynamic param routes like ':sessionId' or ':pathMatch(.*)*' are not navigation targets
  return route.path.includes(':') || route.path.includes('*')
}

/** Collect top-level routes (children are sub-routes, not main nav targets). */
function topLevelRoutes(): RouteRecordRaw[] {
  return routes.filter((r) => !isRedirectOrCatchAll(r))
}

/** Collect all absolute route paths recursively (including children). */
function allRoutePaths(
  routeList: RouteRecordRaw[] = routes,
  parentPath = '',
): Set<string> {
  const paths = new Set<string>()
  for (const route of routeList) {
    if (typeof route.path !== 'string') continue
    const fullPath = route.path.startsWith('/')
      ? route.path
      : (parentPath ? `${parentPath}/${route.path}` : `/${route.path}`).replace(/\/+/g, '/')
    if (!route.path.includes(':') && !route.path.includes('*') && route.redirect === undefined) {
      paths.add(fullPath)
    }
    const children = (route as RouteRecordRaw & { children?: RouteRecordRaw[] }).children
    if (children) {
      for (const p of allRoutePaths(children, fullPath)) paths.add(p)
    }
  }
  return paths
}

describe('navItems coverage (#6499)', () => {
  it('every top-level requiresAuth route has a navItems entry or is allowlisted', () => {
    const navPaths = new Set(navItems.map((n) => n.to))
    const missing: string[] = []

    for (const route of topLevelRoutes()) {
      if (!requiresAuth(route)) continue
      if (isHiddenByMeta(route)) continue
      if (route.path in INTENTIONALLY_HIDDEN) continue
      if (navPaths.has(route.path)) continue
      missing.push(route.path)
    }

    if (missing.length > 0) {
      throw new Error(
        `The following top-level requiresAuth routes have no navItems entry and are not in INTENTIONALLY_HIDDEN:\n` +
          missing.map((p) => `  - ${p}`).join('\n') +
          `\n\nFix: Either add an entry to src/config/navItems.ts, or set ` +
          `meta.hideInNav: true on the route, or add the route to INTENTIONALLY_HIDDEN ` +
          `in this test with a justification (sub-tab, footer link, admin entrypoint, etc.).`,
      )
    }

    expect(missing).toEqual([])
  })

  it('every navItems entry corresponds to a real route', () => {
    const allPaths = allRoutePaths()
    const orphans = navItems.filter((n) => !allPaths.has(n.to)).map((n) => n.to)

    expect(orphans).toEqual([])
  })

  it('every allowlisted path corresponds to a real route', () => {
    const allPaths = allRoutePaths()
    const stale = Object.keys(INTENTIONALLY_HIDDEN).filter((p) => !allPaths.has(p))

    expect(stale).toEqual([])
  })

  it('canvas is hidden in profileMenuItems when VITE_FEATURE_CANVAS is unset', () => {
    const result = filterByFeatureFlag(profileMenuItems, {})
    expect(result.map((i) => i.to)).not.toContain('/canvas')
  })

  it('canvas is visible in profileMenuItems when VITE_FEATURE_CANVAS=true', () => {
    const result = filterByFeatureFlag(profileMenuItems, { VITE_FEATURE_CANVAS: 'true' })
    expect(result.map((i) => i.to)).toContain('/canvas')
  })

  it('canvas profileMenuItem has featureFlag set to "canvas"', () => {
    const canvasItem = profileMenuItems.find((i) => i.to === '/canvas')
    expect(canvasItem?.featureFlag).toBe('canvas')
  })

  // TASK 1b: Transcriber moved out of the primary nav into the Knowledge sidebar
  // (KnowledgeView.vue); its standalone /transcriber path now redirects to
  // /knowledge/transcriber. The former transcriber-navItem feature-flag tests
  // were removed with the navItem. #9984 retains PRIMARY-nav flag gating, which
  // the canvas + unflagged-item cases below still cover.

  it('canvas fails CLOSED — hidden when its flag is unset, shown only on "true"', () => {
    const hidden = filterByFeatureFlag(profileMenuItems, {})
    expect(hidden.map((i) => i.to)).not.toContain('/canvas')
    const shown = filterByFeatureFlag(profileMenuItems, { VITE_FEATURE_CANVAS: 'true' })
    expect(shown.map((i) => i.to)).toContain('/canvas')
  })

  it('unflagged primary navItems are always visible regardless of env', () => {
    const result = filterByFeatureFlag(navItems, {})
    expect(result.map((i) => i.to)).toEqual(
      expect.arrayContaining(['/home', '/chat', '/knowledge', '/automation']),
    )
  })

  it('allowlist size and route counts (regression sentinel)', () => {
    const allowlistSize = Object.keys(INTENTIONALLY_HIDDEN).length
    const checkedCount = topLevelRoutes().filter(
      (r) => requiresAuth(r) && !isHiddenByMeta(r),
    ).length

    // Sanity: must be checking a meaningful number of routes
    expect(checkedCount).toBeGreaterThan(5)
    // Allowlist should stay small — if it grows, prefer hideInNav meta flag
    expect(allowlistSize).toBeLessThan(15)
  })
})

describe('header icon cluster (#18240)', () => {
  it('every internal icon entry corresponds to a real route', () => {
    const allPaths = allRoutePaths()
    const orphans = navIconItems.filter((i) => i.to && !allPaths.has(i.to)).map((i) => i.to)
    expect(orphans).toEqual([])
  })

  it('every icon entry carries an aria key and a tooltip key', () => {
    for (const item of navIconItems) {
      expect(item.ariaKey, item.labelKey).toMatch(/^nav\./)
      expect(item.tipKey, item.labelKey).toMatch(/^nav\./)
    }
  })

  it('Secrets and Platform admin are advanced; Approvals and Preferences are not', () => {
    const adv = Object.fromEntries(navIconItems.map((i) => [i.labelKey, !!i.adv]))
    expect(adv).toEqual({
      'nav.approvals.aria': false,
      'nav.secrets': true,
      'nav.preferences': false,
      'nav.platformAdmin': true,
    })
  })

  it('Platform admin is external and for admins only, with no router target', () => {
    const admin = navIconItems.find((i) => i.labelKey === 'nav.platformAdmin')!
    expect(admin.to).toBeUndefined()
    expect(typeof admin.href).toBe('function')
    expect(admin.requires).toBe('admin')
  })

  it('Plugins is in no user-app registry (it lives in the SLM console nav)', () => {
    const everywhere = [...navItems, ...navIconItems, ...profileMenuItems, ...adminMenuItems]
    expect(everywhere.map((i) => i.to)).not.toContain('/plugins')
  })

  it('Analytics and Automation are advanced; Home, Chat, Knowledge, Company OS are not', () => {
    const adv = navItems.filter((i) => i.adv).map((i) => i.to)
    expect(adv.sort()).toEqual(['/analytics', '/automation'])
  })

  it('Automation is pinned to the More menu, not the link rail', () => {
    expect(navItems.filter((i) => i.overflow).map((i) => i.to)).toEqual(['/automation'])
  })
})

describe('adminMenuItems coverage (#16933)', () => {
  /**
   * /admin/* routes that carry hideInNav: true, with their full path. The
   * pre-existing ones are children of the /admin parent (#19833), so the parent's
   * children are flattened to `/admin/<child>`; routes still top-level count too.
   */
  function hiddenAdminRoutes(): RouteRecordRaw[] {
    const flat = routes.flatMap((r) =>
      r.path === '/admin' && r.children
        ? r.children.map((c) => ({ ...c, path: `/admin/${c.path}` }) as RouteRecordRaw)
        : [r],
    )
    // A record that only sends an old address to the SLM is not a screen of this app, so no menu lists it.
    const leavesForSlm = new Set(SLM_REDIRECTS.map((r) => r.path))
    return flat.filter(
      (r) =>
        !leavesForSlm.has(r.path) &&
        !isRedirectOrCatchAll(r) &&
        typeof r.path === 'string' &&
        r.path.startsWith('/admin/') &&
        isHiddenByMeta(r),
    )
  }

  it('every hideInNav /admin/* route has an adminMenuItems entry or is allowlisted', () => {
    const adminPaths = new Set(adminMenuItems.map((n) => n.to))
    const missing = hiddenAdminRoutes()
      .map((r) => r.path as string)
      .filter((p) => !(p in INTENTIONALLY_HIDDEN) && !adminPaths.has(p))

    if (missing.length > 0) {
      throw new Error(
        `The following /admin/* routes carry hideInNav: true but have no adminMenuItems ` +
          `entry and are not in INTENTIONALLY_HIDDEN:\n` +
          missing.map((p) => `  - ${p}`).join('\n') +
          `\n\nhideInNav: true does not mean "unreachable is fine" for an /admin/* route — ` +
          `it means "listed in adminMenuItems instead of the main nav" (#16933). Add an ` +
          `entry to src/config/navItems.ts's adminMenuItems, or add the route to ` +
          `INTENTIONALLY_HIDDEN above with a justification.`,
      )
    }

    expect(missing).toEqual([])
  })

  it('every adminMenuItems entry corresponds to a real route', () => {
    const allPaths = allRoutePaths()
    const orphans = adminMenuItems.filter((n) => !allPaths.has(n.to)).map((n) => n.to)

    expect(orphans).toEqual([])
  })

  it('sanity: is checking a non-empty, real set of admin routes (mutation proof, #16933 AC4)', () => {
    // Not a fabricated route: at least the pre-existing sibling admin pages
    // must be present, so a change that broke discovery of /admin/* routes
    // entirely (not just missed one entry) would also be caught here.
    const hidden = hiddenAdminRoutes().map((r) => r.path)
    expect(hidden).toEqual(expect.arrayContaining(['/admin/advanced-control', '/admin/budget-policies', '/admin/cleanup-proposals']))

    // The actual mutation proof: drop a real adminMenuItems entry and confirm
    // the coverage check above would have caught it -- reusing the same
    // matching logic the real test uses, not a hand-rolled re-implementation
    // that could drift from it.
    const withoutBudgets = adminMenuItems.filter((n) => n.to !== '/admin/budget-policies')
    const adminPathsWithoutBudgets = new Set(withoutBudgets.map((n) => n.to))
    const missingWithoutBudgets = hidden.filter(
      (p) => !(p in INTENTIONALLY_HIDDEN) && !adminPathsWithoutBudgets.has(p),
    )
    expect(missingWithoutBudgets).toEqual(['/admin/budget-policies'])
  })
})
