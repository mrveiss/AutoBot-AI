// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Preview of the OAuth app credentials that stored sign-ins carry (#22219, #13630).
 *
 * Read-only: the backend counts, writes nothing and never returns a credential. Admin only.
 * The `/autobot-api` proxy strips its prefix, so this reaches `/api/admin/oauth-bundle-strip`.
 */

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

export interface OauthBundleStripPreview {
  /** outcome -> provider -> number of stored sign-ins; `stripped` means "would be stripped". */
  outcomes: Record<string, Record<string, number>>
  /** outcome -> record ids, never values. */
  bundle_ids: Record<string, string[]>
}

export function useOauthBundleStripApi() {
  const client = createAutobotBackendClient()

  function getOauthBundleStripPreview(): Promise<OauthBundleStripPreview> {
    // One attempt: every attempt opens each stored sign-in again and records that access.
    return client.get<OauthBundleStripPreview>('/admin/oauth-bundle-strip', { maxRetries: 1 })
  }

  return { getOauthBundleStripPreview }
}
