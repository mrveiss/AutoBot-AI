// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The server refuses a recording that is not what its name says, so the name follows the recorder (#17993). */
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import apiClient from '@/utils/ApiClient'
import { transcribeSpeech } from '../localSpeech'

describe('transcribeSpeech', () => {
  beforeEach(() => {
    vi.mocked(apiClient.callRaw).mockReset().mockResolvedValue(new Response(JSON.stringify({ text: 'labdien' })))
  })

  it.each([
    ['audio/webm;codecs=opus', 'speech.webm'],
    ['audio/mp4', 'speech.mp4'],
    ['audio/ogg; codecs=opus', 'speech.ogg'],
    ['audio/wav', 'speech.wav'],
    ['', 'speech'],
  ])('names a recording of type "%s" %s', async (type, name) => {
    await transcribeSpeech(new Blob(['sound'], { type }), 'lv')
    const [, , init] = vi.mocked(apiClient.callRaw).mock.calls[0] as unknown as [string, string, { body: FormData }]
    expect((init.body.get('audio') as File).name).toBe(name)
  })
})
