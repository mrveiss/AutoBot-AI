// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The text of a "content was held back" notice (#17820). The backend sends the kind of source and the reason,
 * never the content; the wording is rendered here in the reader's language. A kind or reason from a newer
 * backend reads as an outside source, flagged.
 */

import i18n from '@/i18n'

export const CONTENT_SOURCE_KINDS = ['mcp', 'web', 'web_title', 'rag', 'history', 'file', 'stdout', 'unknown'] as const
export const CONTENT_WITHHELD_REASONS = ['flagged', 'unchecked'] as const

export function contentNoticeText(metadata: Record<string, unknown> | undefined): string {
  const kind = CONTENT_SOURCE_KINDS.find((known) => known === metadata?.source_kind) ?? 'unknown'
  const reason = CONTENT_WITHHELD_REASONS.find((known) => known === metadata?.reason) ?? 'flagged'
  return i18n.global.t(`chat.contentNotice.${reason}`, { source: i18n.global.t(`chat.contentNotice.source.${kind}`) })
}
