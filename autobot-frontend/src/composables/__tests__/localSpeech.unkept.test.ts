// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** A clip that must not be saved says so to the server, and its refusal has its own text (#20976). */
import { describe, expect, it, vi } from 'vitest'

vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import apiClient from '@/utils/ApiClient'
import { transcribeSpeech } from '../localSpeech'

describe('transcribeSpeech of a clip that must not be saved', () => {
  it('sends the flag, and answers the refusal with its notice', async () => {
    const body = JSON.stringify({ detail: { code: 'voice.clip_too_long' } })
    vi.mocked(apiClient.callRaw).mockResolvedValue(new Response(body, { status: 413 }))

    const heard = await transcribeSpeech(new Blob(['sound']), 'lv', undefined, { previous: '', unkept: true })

    const [, , init] = vi.mocked(apiClient.callRaw).mock.calls[0] as unknown as [string, string, { body: FormData }]
    expect(init.body.get('keep_if_long')).toBe('false')
    expect(heard.notice).toEqual({ tone: 'error', messageKey: 'transcriber.queued.tooLongUnkept', recordingId: null })
  })
})
