// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { loginUrl } from '@/router/redirectTarget'
import { clearStoredAuth } from '@/utils/authToken'

/**
 * Forget a session the server rejected: the stored token and user, and the store that says "signed in" (#972), which
 * would keep the login page shut. Where the person goes next is up to the caller.
 */
export function forgetRejectedSession(): void {
  clearStoredAuth()
  // Imported when needed: the store itself sends requests.
  import('@/stores/useUserStore').then(({ useUserStore }) => {
    try { useUserStore().logout() } catch { /* ignore if store unavailable */ }
  })
}

/**
 * The one session-expiry handler of the HTTP clients (#14080): forget the session and open the login page, which
 * brings the person back to the page they were on. Nothing moves when they are on the login page already.
 */
export function leaveRejectedSession(): void {
  forgetRejectedSession()
  if (typeof window === 'undefined' || window.location.pathname.includes('/login')) return
  window.location.href = loginUrl(window.location)
}
