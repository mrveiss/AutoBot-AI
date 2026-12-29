// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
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
