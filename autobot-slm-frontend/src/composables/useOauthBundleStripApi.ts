// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The OAuth app credentials that stored sign-ins carry: a preview (#22219, #13630), and the
 * proposal to remove them (#24102).
 *
 * The preview counts, writes nothing and never returns a credential. The proposal creates an
 * approval request and nothing else. Admin only.
 * The `/autobot-api` proxy strips its prefix, so this reaches `/api/admin/oauth-bundle-strip`.
 */

import { createAutobotBackendClient } from '@/composables/useAutobotApi'
import type { CleanupProposalResult } from '@/composables/useKnowledgeCleanupApi'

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

  /** The backup is checked when a person approves the proposal, not here. */
  function proposeOauthBundleStrip(backupReference: string): Promise<CleanupProposalResult> {
    return client.post<CleanupProposalResult>('/admin/oauth-bundle-strip/requests', {
      backup_reference: backupReference,
    })
  }

  return { getOauthBundleStripPreview, proposeOauthBundleStrip }
}
