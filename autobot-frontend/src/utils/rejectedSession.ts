// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { clearStoredAuth } from '@/utils/authToken'

let holds = 0

/**
 * Keep a 401 from ending the session and reloading the page while the app is ending it itself and has something to
 * say on the next page (a password change, #23803). Returns the release; every hold releases only itself.
 * While held, nothing is forgotten either, so a session that turns out to be dead still redirects on a later request.
 */
export function holdSessionRedirect(): () => void {
  holds += 1
  let released = false
  return () => {
    if (!released) holds -= 1
    released = true
  }
}

export function isSessionRedirectHeld(): boolean {
  return holds > 0
}

/**
 * Forget a session the server rejected: the stored token and user, and the store that says "signed in" (#972), which
 * would keep the login page shut. Where the person goes next is up to the caller.
 */
export function forgetRejectedSession(): void {
  if (isSessionRedirectHeld()) return
  clearStoredAuth()
  // Imported when needed: the store itself sends requests.
  import('@/stores/useUserStore').then(({ useUserStore }) => {
    try { useUserStore().logout() } catch { /* ignore if store unavailable */ }
  })
}
