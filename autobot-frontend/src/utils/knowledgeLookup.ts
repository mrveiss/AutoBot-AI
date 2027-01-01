// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The reply of a turn that no model answered (#24536): the knowledge base passages that match the question.
 *
 * The backend (`chat_workflow/knowledge_lookup.py`) writes one English sentence as the first paragraph and the
 * passages after it. The sentence is rendered here in the reader's language.
 */

import i18n from '@/i18n'

/** The message type of a lookup: `type` in the stream, `messageType` in the stored message. */
export const KNOWLEDGE_LOOKUP_TYPE = 'knowledge_lookup'

/** The text a message shows: a lookup's with its first sentence translated, any other message's as it is. */
export function lookupText(message: { type?: string; content: string }): string {
  if (message.type !== KNOWLEDGE_LOOKUP_TYPE) return message.content
  const [, ...passages] = message.content.split('\n\n')
  const sentence = i18n.global.t(`chat.knowledgeLookup.${passages.length ? 'found' : 'nothingFound'}`)
  return [sentence, ...passages].join('\n\n')
}
