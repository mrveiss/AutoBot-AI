// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The open chat is remembered per surface (#23167): the personal /chat has one key, each company's CEO chat its
 * own. One shared key let a page restore a chat that belongs to another surface, which the backend refuses.
 * Split out of useChatStore (size ceiling), together with the store's persistence serializer.
 */
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('ChatSurfaceSession')

const LEGACY_STORE_KEY = 'autobot-chat-store'
export const PERSONAL_SESSION_KEY = 'autobot-chat-session:personal'
const COMPANY_SESSION_PREFIX = 'autobot-chat-session:company:'
const CEO_CHAT_PATH = /^\/llc\/companies\/([^/]+)\/ceo-chat(?:\/|$)/

export function companySessionKey(companyId: string): string {
  return `${COMPANY_SESSION_PREFIX}${companyId}`
}

/** The storage key of the surface the page is on: a company's CEO chat, else the personal /chat. */
export function currentSurfaceKey(path: string = typeof window === 'undefined' ? '' : window.location.pathname): string {
  const match = CEO_CHAT_PATH.exec(path)
  return match ? companySessionKey(decodeURIComponent(match[1])) : PERSONAL_SESSION_KEY
}

/** The remembered chat, or null when none is stored. A storage failure is NOT "none": it throws (see the callers). */
export function readSurfaceSession(key: string): string | null {
  return localStorage.getItem(key) || null
}

/** True when the value is stored (or cleared); false when storage refused it, so a caller keeps its other copy. */
export function writeSurfaceSession(key: string, sessionId: string | null): boolean {
  try {
    if (sessionId) localStorage.setItem(key, sessionId)
    else localStorage.removeItem(key)
    return true
  } catch (error) {
    logger.warn('Could not persist the open chat:', error)
    return false
  }
}

/** Like readSurfaceSession for a caller that cannot act on a failure: it is logged, and the chat starts unselected. */
export function readSurfaceSessionOrUnknown(key: string): string | null {
  try {
    return readSurfaceSession(key)
  } catch (error) {
    logger.warn('Could not read the remembered open chat; none is restored:', error)
    return null
  }
}

/**
 * Once: the open chat the old shared key held was a personal /chat chat, so it moves to the personal key and
 * is dropped from the shared blob. A personal key already set wins (the move already happened).
 */
export function migrateLegacyCurrentSession(): void {
  try {
    const raw = localStorage.getItem(LEGACY_STORE_KEY)
    const blob = raw ? JSON.parse(raw) : null
    if (!blob || !('currentSessionId' in blob)) return
    const legacy = blob.currentSessionId
    // The legacy copy is dropped only once the personal key holds the id (or already held one): a refused write
    // (storage quota) keeps the recoverable copy for the next load.
    const stored = typeof legacy !== 'string' || !legacy || readSurfaceSession(PERSONAL_SESSION_KEY) !== null
      || writeSurfaceSession(PERSONAL_SESSION_KEY, legacy)
    if (!stored) return
    delete blob.currentSessionId
    localStorage.setItem(LEGACY_STORE_KEY, JSON.stringify(blob))
  } catch (error) {
    logger.warn('Could not migrate the persisted open chat:', error)
  }
}

/**
 * A listed chat that carries a company is not a personal chat: on the personal surface the open chat is closed
 * when the loaded /chat list says so (a migrated or restored id may be a CEO or company chat, #23167).
 */
export function closeOpenChatIfCompanyTagged(
  store: { currentSessionId: string | null },
  listed: ReadonlyArray<{ id?: string; companyId?: string; company_id?: string }>,
): void {
  if (currentSurfaceKey() !== PERSONAL_SESSION_KEY || !store.currentSessionId) return
  const open = listed.find((s) => s.id === store.currentSessionId)
  if (open && (open.companyId || open.company_id)) store.currentSessionId = null
}

/** The open chat to start the store with: the surface's own, after the one-time migration. */
export function initialCurrentSessionId(): string | null {
  migrateLegacyCurrentSession()
  return readSurfaceSessionOrUnknown(currentSurfaceKey())
}

/** The shared blob persists the chat list and sidebar state; message bodies and the open chat never ride in it. */
export const chatStoreSerializer = {
  deserialize: (value: string) => {
    try {
      const parsed = JSON.parse(value)
      delete parsed.currentSessionId // restored per surface, never from the shared blob
      // Reconstruct sessions with empty messages (discarding persisted message bodies)
      if (parsed.sessions && Array.isArray(parsed.sessions)) {
        parsed.sessions = parsed.sessions.map((session: Record<string, unknown>) => ({
          id: session.id,
          title: session.title,
          messages: [],
          createdAt: session.createdAt ? new Date(session.createdAt as string) : undefined,
          updatedAt: session.updatedAt ? new Date(session.updatedAt as string) : undefined,
          isActive: false,
          companyId: session.companyId,
          unlisted: session.unlisted,
        }))
      }
      return parsed
    } catch {
      return {}
    }
  },
  serialize: (value: Record<string, unknown>) => {
    const copy = { ...value }
    // MVA-164: Strip message bodies before persisting
    if (copy.sessions && Array.isArray(copy.sessions)) {
      copy.sessions = (copy.sessions as Array<Record<string, unknown>>).map((session) => ({
        id: session.id,
        title: session.title,
        createdAt: session.createdAt,
        updatedAt: session.updatedAt,
        isActive: session.isActive,
        companyId: session.companyId, // #24031: without these two, a chat that no list holds looks like a local one
        unlisted: session.unlisted,
        // Explicitly exclude: messages, owner, collaborators, activities, sessionSecrets, desktopSession
      }))
    }
    return JSON.stringify(copy)
  },
}
