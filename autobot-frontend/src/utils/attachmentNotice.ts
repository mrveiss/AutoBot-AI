// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Tell the user why an attached file was not used, or only partly (#20195).
 *
 * The backend streams an `attachment_notice` message with `metadata.code` (and `filename` / `limit` where
 * they apply); the text is rendered here from `chat.attachmentNotice.<code>` in the user's language. An
 * unknown code (a newer backend) falls back to the generic "could not be read" text rather than showing
 * nothing.
 */

import i18n from '@/i18n'
import { useToast } from '@/composables/useToast'
import { contentNoticeText } from '@/utils/contentNotice'

export const ATTACHMENT_NOTICE_CODES = [
  'unavailable',
  'too_many',
  'image',
  'unsupported',
  'unreadable',
  'empty',
  'truncated',
  'truncated_legacy',
  'over_budget',
  'over_window',
  'screenshot',
  'screenshot_unresolved',
] as const

export type AttachmentNoticeCode = (typeof ATTACHMENT_NOTICE_CODES)[number]

export interface AttachmentNoticeMetadata {
  code?: string
  filename?: string
  limit?: number
  used?: number
  total?: number
}

export function attachmentNoticeText(metadata: AttachmentNoticeMetadata | undefined): string {
  const known = ATTACHMENT_NOTICE_CODES.find((code) => code === metadata?.code)
  // A notice stored before #22016 carries no counts: it keeps its old wording rather than "first  of  characters".
  const legacy = known === 'truncated' && (metadata?.used == null || metadata?.total == null)
  return i18n.global.t(`chat.attachmentNotice.${legacy ? 'truncated_legacy' : (known ?? 'unreadable')}`, {
    filename: metadata?.filename ?? '',
    limit: metadata?.limit ?? '',
    used: metadata?.used ?? '',
    total: metadata?.total ?? '',
  })
}

export function showAttachmentNotice(metadata: AttachmentNoticeMetadata | undefined): void {
  useToast().showToast(attachmentNoticeText(metadata), 'warning')
}

/** Message types that are the page telling the person something: never a reply, never renamed (#17820). */
const NOTICE_TYPES: readonly string[] = ['attachment_notice', 'content_notice']

export function isNoticeType(type: string | undefined): boolean {
  return !!type && NOTICE_TYPES.includes(type)
}

/** Toast a streamed notice frame. False for any other frame, which the caller then handles (#17820). */
export function showStreamNotice(type: string | undefined, metadata: Record<string, unknown> | undefined): boolean {
  if (!isNoticeType(type)) return false
  if (type === 'content_notice') useToast().showToast(contentNoticeText(metadata), 'warning')
  else showAttachmentNotice(metadata as AttachmentNoticeMetadata | undefined)
  return true
}

interface StoredMessage {
  text?: string
  content?: string
  messageType?: string
  type?: string
  metadata?: Record<string, unknown>
  rawData?: Record<string, unknown>
}

/**
 * The text a stored chat message shows (#21006). A stored attachment notice is rendered from its code
 * through the same `chat.attachmentNotice.<code>` path as the live stream, in the reader's language; the
 * backend's English fallback text is only for clients that do not know the key.
 */
export function storedMessageText(msg: StoredMessage): string {
  const type = msg.messageType || msg.type
  if (type === 'attachment_notice') {
    return attachmentNoticeText((msg.metadata || msg.rawData) as AttachmentNoticeMetadata | undefined)
  }
  if (type === 'content_notice') return contentNoticeText(msg.metadata || msg.rawData) // #17820
  return msg.text || msg.content || ''
}
