// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24405: the page keeps no text limit of its own; it asks the server once, and again after a failure or a refusal.

import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.unmock('@/composables/voiceTextLimit')
vi.mock('@/composables/voiceOutputNotices', () => ({ notifyTextTooLong: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))

import { notifyTextTooLong } from '@/composables/voiceOutputNotices'
import apiClient from '@/utils/ApiClient'
import { forgetSpeechTextLimit, speechTextLimit, textRefused } from '../voiceTextLimit'

const answer = (limit: number) => ({ max_text_chars: limit })

describe('voiceTextLimit', () => {
  beforeEach(() => {
    forgetSpeechTextLimit()
    vi.clearAllMocks()
  })

  it('asks once and keeps the answer', async () => {
    vi.mocked(apiClient.call).mockResolvedValue(answer(300))

    expect(await Promise.all([speechTextLimit(), speechTextLimit()])).toEqual([300, 300])
    expect(apiClient.call).toHaveBeenCalledTimes(1)
    expect(apiClient.call).toHaveBeenCalledWith('get', '/api/voice/limits', {
      timeout: 3000,
      maxRetries: 1,
      keepSessionOn401: true,
      suppressErrorLog: true,
    })
  })

  it('knows no limit after a failed answer, and asks again', async () => {
    vi.mocked(apiClient.call).mockRejectedValueOnce(new Error('HTTP 503')).mockResolvedValue(answer(300))

    expect(await speechTextLimit()).toBeNull()
    expect(await speechTextLimit()).toBe(300)
  })

  it('says a refusal and asks for the limit again', async () => {
    vi.mocked(apiClient.call).mockResolvedValueOnce(answer(300)).mockResolvedValue(answer(200))
    await speechTextLimit()

    textRefused()

    expect(notifyTextTooLong).toHaveBeenCalledTimes(1)
    expect(await speechTextLimit()).toBe(200)
  })
})
