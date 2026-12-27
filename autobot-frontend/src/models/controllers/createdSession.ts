// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { useChatStore } from '@/stores/useChatStore'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('createdSession')

// Module-level so it outlives the view: leaving for /chat unmounts it, and the next visit is a new instance.
const latestVisit = new Map<string, number>()

/** Start a visit to a company's CEO chat; the predicate is false once a newer visit to it has started (#23189). */
export function beginCompanyVisit(company: string): () => boolean {
  const mine = (latestVisit.get(company) ?? 0) + 1
  latestVisit.set(company, mine)
  return () => latestVisit.get(company) === mine
}

/** What a chat started under this request context is created with: its company, or nothing on the personal /chat. */
export function companyMetadata(context?: Record<string, unknown>): Record<string, unknown> | undefined {
  const company = context?.company_id
  return typeof company === 'string' && company ? { company_id: company } : undefined
}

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
  if (created && metadata?.session_kind === 'agent') created.unlisted = true // the list route leaves these out
}
