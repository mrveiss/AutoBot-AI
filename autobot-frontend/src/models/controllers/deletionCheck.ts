// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('ChatDeletion')

/** Note in the log whether a deleted chat has left the saved list too. The store saves by itself, a moment later. */
export async function confirmDeletionPersisted(sessionId: string): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 100))
  try {
    const saved = localStorage.getItem('autobot-chat-store')
    if (!saved) return
    const sessions: Array<{ id?: string }> = JSON.parse(saved).sessions ?? []
    if (sessions.some((s) => s.id === sessionId)) {
      logger.warn('Chat still exists in localStorage - persistence may have failed')
    } else {
      logger.debug('Chat deletion confirmed in localStorage')
    }
  } catch (error) {
    logger.warn('Could not verify localStorage persistence:', error)
  }
}
