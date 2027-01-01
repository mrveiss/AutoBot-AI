// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import apiClient from '@/utils/ApiClient'
import { getApiBase } from '@/config/ssot-config'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('cancelOwnTurn')

/** Cancel this person's running turn of a chat (#16805); approval waits and other people's turns are kept. */
export async function cancelOwnTurn(chatId: string): Promise<void> {
  try {
    await apiClient.post(`${getApiBase()}/chat/sessions/${encodeURIComponent(chatId)}/turn/cancel?scope=own`, {})
  } catch (error) {
    logger.warn('Cancelling the interrupted turn failed:', error instanceof Error ? error.message : error)
  }
}
