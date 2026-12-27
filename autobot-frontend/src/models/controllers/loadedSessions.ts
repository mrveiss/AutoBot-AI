// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { ChatSession } from '@/stores/useChatStore'
import { closeOpenChatIfCompanyTagged } from '@/stores/chatSurfaceSession'

/** The store's import surface; the listed entries come from the repository. */
interface SessionImporter {
  currentSessionId: string | null
  importSession(session: ChatSession): void
}

/** The parts of the store that say which chats are held and which one is open. */
export interface HeldChats {
  sessions: Array<{ id: string; unlisted?: boolean }>
  currentSessionId: string | null
  isTyping: boolean
}

/**
 * Hold only the chats that `stays` accepts, and close the open one unless it is among them. Those that stay never
 * leave the list, so a running answer and a pending approval stay with them: the store drops an approval as soon as
 * its chat is not in the list.
 */
function holdOnly(store: HeldChats, stays: (chat: { id: string; unlisted?: boolean }) => boolean): void {
  store.sessions = store.sessions.filter(stays)
  if (store.sessions.some((s) => s.id === store.currentSessionId)) return
  store.currentSessionId = null
  store.isTyping = false
}

/**
 * Clear the list for a reload. A chat that the server never lists stays, and stays open: its absence from the
 * list does not say that it is gone (#24031).
 */
export function clearForReload(store: HeldChats): void {
  holdOnly(store, (s) => s.unlisted === true)
}

/** Let go of a chat that the server says is gone. No list could say it, so this does not wait for one (#24031). */
export function dropGoneChat(store: HeldChats, sessionId: string): void {
  holdOnly(store, (s) => s.id !== sessionId)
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
