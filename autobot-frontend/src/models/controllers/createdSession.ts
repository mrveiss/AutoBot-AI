// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { useChatStore } from '@/stores/useChatStore'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('createdSession')

/**
 * Adopt a chat the backend just created into the local store (#23189).
 *
 * The chat carries the company it was created for, so a late result is listed in that company's filtered list
 * (the Company OS sidebar lists on `companyId`). `superseded` means a newer visit to the same surface took over:
 * the store then lists the chat without opening it or saving it over the newer visit's slot.
 */
export function adoptCreatedSession(
  store: ReturnType<typeof useChatStore>,
  title: string | undefined,
  sessionId: string,
  surface: string,
  superseded: boolean,
  metadata?: Record<string, unknown>,
): void {
  const localSessionId = store.createNewSession(title, sessionId, surface, superseded)
  if (localSessionId !== sessionId) {
    // This shouldn't happen since we're passing the sessionId to createNewSession
    logger.warn(`Session ID mismatch: generated ${sessionId}, store created ${localSessionId}`)
  }
  const company = metadata?.company_id
  const created = store.sessions.find((s) => s.id === localSessionId)
  if (created && typeof company === 'string' && company) created.companyId = company
}
