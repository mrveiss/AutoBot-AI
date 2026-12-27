// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The backend answers a chat of another company with the canonical 403 (OtherCompanyRefusal,
 * autobot-backend/security/session_company.py:115, detail "Forbidden"), the same text as any other 403. So the
 * status alone is not the signal: it is a company refusal when the active company's chat list no longer holds
 * the chat (#23167). A chat that no list holds (`unlisted`) is asked for by itself instead (#24031). The chat is
 * closed and the person is told; the caller does not retry.
 */
import i18n from '@/i18n'
import { chatRepository } from '@/models/repositories'
import { dropGoneChat, type HeldChats } from './loadedSessions'

const GONE_STATUSES = [403, 404]

/** Whether the server's answer to a request for one chat says that the caller has no such chat (HttpError.status). */
export function saysChatIsGone(error: unknown): boolean {
  return GONE_STATUSES.includes((error as { status?: number } | null)?.status ?? 0)
}

async function isGone(sessionId: string): Promise<boolean> {
  try {
    await chatRepository.getChatMessages(sessionId)
    return false
  } catch (error) {
    return saysChatIsGone(error)
  }
}

/**
 * Thrown once a company refusal has been handled (chat closed, person told): the send FAILED, so the composer's
 * catch restores the draft and attachments, while the controller does not report it a second time (#23167).
 */
export class CompanyRefusalHandled extends Error {
  constructor() {
    super(i18n.global.t('chat.errors.otherCompany'))
    this.name = 'CompanyRefusalHandled'
  }
}

export async function closeOnCompanyRefusal(
  error: unknown,
  sessionId: string,
  chats: HeldChats,
  reloadScoped: () => Promise<void>,
  notify: (message: string) => void,
): Promise<boolean> {
  if ((error as { status?: number } | null)?.status !== 403) return false
  const unlisted = chats.sessions.some((s) => s.id === sessionId && s.unlisted)
  // before the reload, which may fail or be overtaken by a newer one: neither may bring this chat back
  if (unlisted && (await isGone(sessionId))) dropGoneChat(chats, sessionId)
  await reloadScoped() // drops an open chat that the active company's list does not hold
  if (chats.sessions.some((s) => s.id === sessionId)) return false
  notify(i18n.global.t('chat.errors.otherCompany'))
  return true
}
