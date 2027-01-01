// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24405: the page keeps no text limit of its own; it asks the server once, and again after a failure or a refusal.

import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.unmock('@/composables/voiceTextLimit')
vi.mock('@/composables/voiceOutputNotices', () => ({ notifyTextTooLong: vi.fn() }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))

import { notifyTextTooLong } from '@/composables/voiceOutputNotices'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { forgetSpeechTextLimit, speechTextLimit, textRefused } from '../voiceTextLimit'

const answer = (limit: unknown) => ({ ok: true, json: async () => ({ max_text_chars: limit }) }) as unknown as Response

describe('voiceTextLimit', () => {
  beforeEach(() => {
    forgetSpeechTextLimit()
    vi.clearAllMocks()
  })

  it('asks once and keeps the answer', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValue(answer(300))

    expect(await Promise.all([speechTextLimit(), speechTextLimit()])).toEqual([300, 300])
    expect(fetchWithAuth).toHaveBeenCalledTimes(1)
    expect(vi.mocked(fetchWithAuth).mock.calls[0][0]).toBe('/api/voice/limits')
  })

  it('knows no limit after a failed answer, and asks again', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValueOnce({ ok: false } as Response).mockResolvedValue(answer(300))

    expect(await speechTextLimit()).toBeNull()
    expect(await speechTextLimit()).toBe(300)
  })

  it('says a refusal and asks for the limit again', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValueOnce(answer(300)).mockResolvedValue(answer(200))
    await speechTextLimit()

    textRefused()

    expect(notifyTextTooLong).toHaveBeenCalledTimes(1)
    expect(await speechTextLimit()).toBe(200)
  })
})
