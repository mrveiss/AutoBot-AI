// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { ChatSession } from '@/stores/useChatStore'
import { closeOpenChatIfCompanyTagged } from '@/stores/chatSurfaceSession'

/** The store's import surface; the listed entries come from the repository. */
interface SessionImporter {
  currentSessionId: string | null
  importSession(session: ChatSession): void
}

/** The store as a reload clears it. */
interface SessionReloader extends SessionImporter {
  activeChatContext?: Record<string, unknown>
  currentSession?: ChatSession
  clearAllSessions(): void
}

/**
 * Clear the list for a reload. On a company's CEO page the open chat stays open and saved: the list route never
 * returns CEO chats, so its answer does not say that the chat is gone (#24031).
 */
export function clearForReload(store: SessionReloader): void {
  const open = store.activeChatContext?.company_id ? store.currentSession : undefined
  store.clearAllSessions()
  if (!open) return
  store.importSession(open)
  store.currentSessionId = open.id
}

/**
 * Put a loaded session list into the store. The store needs isActive (#9724). Dates are taken as the
 * repository mapped them (#20865): re-deriving them from snake_case fields it does not return produced
 * Invalid Date.
 */
export function importLoadedSessions(
  store: SessionImporter,
  sessions: Array<Partial<ChatSession>>,
): void {
  sessions.forEach((session) => {
    store.importSession({ ...session, title: session.title ?? '', isActive: false } as ChatSession)
  })
  closeOpenChatIfCompanyTagged(store, sessions) // #23167: a company chat is not a personal one
}
