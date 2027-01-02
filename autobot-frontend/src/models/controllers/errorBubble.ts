// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import type { useChatStore } from '@/stores/useChatStore'

/**
 * The bubble a streamed `error` frame is written into (#24603): the stream's last one while it is empty or already an error,
 * else a new one, so text the person already read stays. Null when the originating chat is gone.
 */
export function errorBubbleId(
  store: ReturnType<typeof useChatStore>,
  lastId: string | null,
  sessionId?: string
): string | null {
  const owner = sessionId === undefined ? store.currentSession : store.sessions.find(s => s.id === sessionId)
  const last = owner?.messages.find(m => m.id === lastId)
  if (last && (last.status === 'error' || !last.content.trim())) return last.id
  return store.addMessage({ content: '', sender: 'assistant' }, sessionId) || null
}
