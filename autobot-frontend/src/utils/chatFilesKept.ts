// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { isHttpError } from '@autobot/ui'

/** The refusal of a chat delete whose files could not all be transferred (#24161). */

export interface ChatFilesKept {
  /** Files that were not moved. */
  files: string[]
  /** Files copied to the destination whose original stayed in the chat. */
  originalsKept: string[]
}

interface KeptDetail {
  files?: string[]
  originals_kept?: string[]
}

/** The files named by a `chat_files_kept` refusal; null for any other error. */
export function chatFilesKept(error: unknown): ChatFilesKept | null {
  if (!isHttpError(error) || error.code !== 'chat_files_kept') return null
  const detail = error.details?.detail as KeptDetail
  return { files: detail.files ?? [], originalsKept: detail.originals_kept ?? [] }
}

type Translate = (key: string, params: Record<string, unknown>) => string

/** The one translated text for that refusal: the lead sentence, then each non-empty list of names. */
export function describeChatFilesKept(kept: ChatFilesKept, t: Translate): string {
  const lines = [t('chat.sidebar.filesKept', {})]
  if (kept.files.length) lines.push(t('chat.sidebar.filesNotMoved', { files: kept.files.join(', ') }))
  if (kept.originalsKept.length) {
    lines.push(t('chat.sidebar.filesCopiedKept', { files: kept.originalsKept.join(', ') }))
  }
  return lines.join(' ')
}
