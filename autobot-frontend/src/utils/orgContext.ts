// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * orgContext — resolves the currently-selected LLC company id so it can be
 * attached as the `X-Organization-Id` header on Company OS requests (see `isCompanySurface`).
 *
 * Org-scoped Company OS endpoints resolve tenant context from this header;
 * without it they reject with 400 "Organization context required" (#10750 A5).
 *
 * Resolution order (single source of truth = the llcCompany Pinia store):
 *   1. live Pinia store  — `useLlcCompanyStore().selectedCompanyId`
 *   2. persisted value   — localStorage key written by the store's
 *      pinia-plugin-persistedstate config (`pick: ['selectedCompanyId']`)
 *
 * The store cannot be imported at the ApiClient/fetchWithAuth layer (the store
 * imports ApiClient → circular), so when Pinia is not yet active we read the
 * persisted selection directly. Both paths return the SAME value.
 */

import { getActivePinia } from 'pinia'
import { ref } from 'vue'

// Must match the `persist.key` in useLlcCompanyStore.ts.
const LLC_COMPANY_STORAGE_KEY = 'autobot-llc-company'

/** Read the persisted selection written by pinia-plugin-persistedstate. */
function readPersistedCompanyId(): string {
  try {
    if (typeof localStorage === 'undefined') return ''
    const stored = localStorage.getItem(LLC_COMPANY_STORAGE_KEY)
    if (!stored) return ''
    const parsed: { selectedCompanyId?: unknown } = JSON.parse(stored)
    return typeof parsed.selectedCompanyId === 'string' ? parsed.selectedCompanyId : ''
  } catch {
    return ''
  }
}

/**
 * Returns the selected company id, or '' when none is selected / unavailable
 * (SSR, no Pinia, no persisted value). Prefers the live store; falls back to
 * the persisted localStorage value so it works at the low-level request layer.
 */
export function getSelectedCompanyId(): string {
  try {
    const pinia = getActivePinia()
    if (pinia) {
      // Defer import to call time so this module has no static dependency on
      // the store (which imports ApiClient — would be circular at the header
      // injection sites). require-style dynamic access keeps it synchronous.
      const stores = (pinia as unknown as {
        _s?: Map<string, { selectedCompanyId?: unknown }>
      })._s
      const store = stores?.get('llcCompany')
      if (store && typeof store.selectedCompanyId === 'string') {
        return store.selectedCompanyId
      }
    }
  } catch {
    // fall through to persisted value
  }
  return readPersistedCompanyId()
}

/**
 * The ONE rule for whether an implicit company rides a request (#23167): only the Company OS surface (`/llc/...`,
 * which includes every company's CEO chat) carries the selected company. The personal `/chat` and every other page
 * do not, so a personal chat is never tagged with, or refused for, the top-bar company. A caller that names a
 * company on purpose (`orgScope`) is unaffected: that header is set by the caller, not implied.
 */
export function isCompanySurface(path: string = typeof window === 'undefined' ? '' : window.location.pathname): boolean {
  return path === '/llc' || path.startsWith('/llc/')
}

// Bumped on every SPA navigation (router.afterEach), so a watcher on getRequestCompanyId re-runs when the page
// crosses between the Company OS surface and the rest: a socket's `company_id` is fixed at connect.
const surfaceVersion = ref(0)
export function noteSurfaceChange(): void {
  surfaceVersion.value++
}

/** The company an implicit header / socket scope carries: the selection on a Company OS surface, else ''. */
export function getRequestCompanyId(): string {
  void surfaceVersion.value // tracked, so a watcher follows the surface as well as the selection
  return isCompanySurface() ? getSelectedCompanyId() : ''
}

/**
 * Mutates the given Headers object to include `X-Organization-Id` when a company applies
 * (see `getRequestCompanyId`). No-op (header omitted) otherwise. Does not overwrite a
 * header the caller already set.
 */
export function applyOrgHeader(headers: Headers): void {
  if (headers.has('X-Organization-Id')) return
  const companyId = getRequestCompanyId()
  if (companyId) {
    headers.set('X-Organization-Id', companyId)
  }
}

/**
 * Request options that scope a call to ONE named company, whichever company is selected.
 * The ApiClient fills the header from the selection only when the caller has not set it, so a view
 * that is showing company X sends this for X. It only picks which company the caller asks about:
 * the backend still resolves the tenant context from the header and checks the caller's membership.
 */
export function orgScope(companyId: string): { headers: { 'X-Organization-Id': string } } {
  return { headers: { 'X-Organization-Id': companyId } }
}

/**
 * A WebSocket URL naming the selected company in the `company_id` query parameter. A browser WebSocket cannot
 * set the `X-Organization-Id` header, so this is how a socket tells the backend its active company; the backend
 * checks the caller's membership exactly as it does for the header. Unchanged when no company is selected or the
 * URL already names one.
 */
export function withCompanyScope(url: string): string {
  const companyId = getRequestCompanyId()
  if (!companyId || /[?&]company_id=/.test(url)) return url
  return `${url}${url.includes('?') ? '&' : '?'}company_id=${encodeURIComponent(companyId)}`
}
