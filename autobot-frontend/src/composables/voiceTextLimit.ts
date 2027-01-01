// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The longest text the server speaks in one request (#24405). The page keeps no number of its own: it asks, and
// while it has no answer it cuts nothing and the server's refusal is said.

import { notifyTextTooLong } from '@/composables/voiceOutputNotices'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('voiceTextLimit')

/** How long the answer is waited for, so that it never holds a reply back for long. */
const LIMIT_TIMEOUT_MS = 3000

/** One attempt within that time, and no sign-out on a 401: a reply waits for this, and may go without it. */
const LIMIT_REQUEST = { timeout: LIMIT_TIMEOUT_MS, maxRetries: 1, keepSessionOn401: true, suppressErrorLog: true }

let _limit: Promise<number | null> | null = null

async function _ask(): Promise<number | null> {
  try {
    const { max_text_chars: limit } = await apiClient.call('get', '/api/voice/limits', LIMIT_REQUEST)
    return Number.isInteger(limit) && limit > 0 ? limit : null
  } catch (error) {
    logger.warn('The speech text limit could not be read', error)
    return null
  }
}

/** The limit in characters; null while the server has not said. One request, and a failed one is asked again. */
export function speechTextLimit(): Promise<number | null> {
  _limit ??= _ask().then((limit) => {
    if (limit === null) _limit = null
    return limit
  })
  return _limit
}

export function forgetSpeechTextLimit(): void {
  _limit = null
}

/** The server refused a text as too long: say so, and ask for the limit again before the next one. */
export function textRefused(): void {
  forgetSpeechTextLimit()
  notifyTextTooLong()
}
