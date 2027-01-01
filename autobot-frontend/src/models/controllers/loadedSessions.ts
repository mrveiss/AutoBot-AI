// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { ChatSession } from '@/stores/useChatStore'
import { closeOpenChatIfCompanyTagged } from '@/stores/chatSurfaceSession'

/** The store's import surface; the listed entries come from the repository. */
interface SessionImporter {
  sessions: Array<{ id: string }>
  currentSessionId: string | null
  importSession(session: ChatSession): void
}

/** The parts of the store that say which chats are held and which one is open. */
export interface HeldChats {
  sessions: Array<{ id: string; unlisted?: boolean }>
  currentSessionId: string | null
  isTyping: boolean
}

function closeOpenChat(store: HeldChats): void {
  store.currentSessionId = null
  store.isTyping = false
}

/**
 * Clear the list for a reload. A chat that the server never lists stays, and stays open: its absence from the
 * list does not say that it is gone (#24031). It never leaves the list, so a running answer and a pending approval
 * stay with it: the store drops an approval as soon as its chat is not in the list. One that is not among
 * `heldWhenAsked`, the chats held when the server was asked for the list, stays too: the answer may not know it.
 * So does a listed chat that is `busy`, with a running answer or an approval that waits (#24051): its messages
 * are not loaded again before that ends, so they stay with it.
 */
export function clearForReload(
  store: HeldChats,
  heldWhenAsked?: ReadonlySet<string>,
  busy: (id: string) => boolean = () => false,
): void {
  store.sessions = store.sessions.filter(
    (s) => s.unlisted || (heldWhenAsked && !heldWhenAsked.has(s.id)) || busy(s.id),
  )
  if (!store.sessions.some((s) => s.id === store.currentSessionId)) closeOpenChat(store)
}

/**
 * Let go of a chat that the server says is gone. No list could say it, so this does not wait for one (#24031).
 * Another chat that the person has opened meanwhile stays open.
 */
export function dropGoneChat(store: HeldChats, sessionId: string): void {
  store.sessions = store.sessions.filter((s) => s.id !== sessionId)
  if (store.currentSessionId === sessionId) closeOpenChat(store)
}

/**
 * Put a loaded session list into the store. The store needs isActive (#9724). Dates are taken as the
 * repository mapped them (#20865): re-deriving them from snake_case fields it does not return produced
 * Invalid Date. The listed chats then stand in the server's order, also those that stayed through the reload, behind
 * the ones that the list doesn't have: the numbered shortcuts count in this order (#24051).
 */
export function importLoadedSessions(
  store: SessionImporter,
  sessions: Array<Partial<ChatSession>>,
): void {
  sessions.forEach((session) => {
    store.importSession({ ...session, title: session.title ?? '', isActive: false, unlisted: false } as ChatSession)
  })
  const place = new Map(sessions.map((session, index) => [session.id, index]))
  const placeOf = (session: { id: string }): number => place.get(session.id) ?? -1
  store.sessions = [...store.sessions].sort((a, b) => placeOf(a) - placeOf(b))
  closeOpenChatIfCompanyTagged(store, sessions) // #23167: a company chat is not a personal one
}
