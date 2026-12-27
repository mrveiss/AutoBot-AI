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
  sessions: ChatSession[]
  clearAllSessions(): void
}

/**
 * Clear the list for a reload. A chat that the server never lists stays, and stays open: its absence from the
 * list does not say that it is gone (#24031). `gone` names the one the server did refuse.
 */
export function clearForReload(store: SessionReloader, gone?: string): void {
  const open = store.currentSessionId
  const kept = store.sessions.filter((s) => s.unlisted && s.id !== gone)
  store.clearAllSessions()
  kept.forEach((s) => store.importSession(s))
  if (kept.some((s) => s.id === open)) store.currentSessionId = open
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
    store.importSession({ ...session, title: session.title ?? '', isActive: false, unlisted: false } as ChatSession)
  })
  closeOpenChatIfCompanyTagged(store, sessions) // #23167: a company chat is not a personal one
}
