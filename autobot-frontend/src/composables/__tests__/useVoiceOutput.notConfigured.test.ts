// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #23066: while no speech provider is chosen, the voice list, read-aloud and a streamed reply each say so. */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { ref } from 'vue'

const mockShowToast = vi.fn()

vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({
    showToast: mockShowToast,
    toasts: { value: [] },
    removeToast: vi.fn(() => undefined),
    clearAllToasts: vi.fn(() => undefined),
  }),
}))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('en') }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({}) }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: async () => 'http://backend' } }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api', getBackendWsUrl: () => 'ws://test' }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: () => undefined, warn: () => undefined, info: () => undefined, debug: () => undefined }),
}))

import i18n from '@/i18n'
import { useVoiceOutput } from '../useVoiceOutput'
import { useVoiceProfiles } from '../useVoiceProfiles'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

const mockFetch = vi.mocked(fetchWithAuth)

const refusal = () =>
  ({ ok: false, status: 503, text: async () => '{"detail":{"code":"voice.speech_not_configured"}}' }) as Response
const answer = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as Response

/** The voice list is answered by *voices*; every synthesis is refused. */
function serve(voices: () => Response): void {
  mockFetch.mockImplementation(async (url) => {
    if (String(url).includes('/voice/voices')) return voices()
    if (String(url).includes('/voice/limits')) return answer({ max_text_chars: 2000 })
    return refusal()
  })
}

const said = () => mockShowToast.mock.calls.map((call) => call[0])

// The notices are rate-limited on Date.now(); each test is far from the last one.
let clock = 90_000_000

describe('speech output that is not configured (#23066)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clock += 3_600_000
    vi.spyOn(Date, 'now').mockImplementation(() => clock)
    vi.stubGlobal(
      'WebSocket',
      class {
        constructor() {
          throw new Error('no socket')
        }
      },
    )
    useVoiceProfiles().voices.value = []
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('is what a refused voice list says', async () => {
    serve(refusal)

    await useVoiceOutput().speak('hello', true)

    expect(said()).toEqual([i18n.global.t('voice.speechNotConfigured')])
    expect(useVoiceProfiles().errorKey.value).toBe('voice.speechNotConfigured')
  })

  it('is what a refused read-aloud says', async () => {
    serve(() => answer({ voices: [{ id: 'alba', name: 'Alba' }] }))

    await useVoiceOutput().speak('hello', true)

    await vi.waitFor(() => expect(said()).toEqual([i18n.global.t('voice.speechNotConfigured')]))
  })

  it('is what a refused streamed reply says', async () => {
    serve(() => answer({ voices: [{ id: 'alba', name: 'Alba' }] }))

    await useVoiceOutput().speakStreaming('hello')

    await vi.waitFor(() => expect(said()).toEqual([i18n.global.t('voice.speechNotConfigured')]))
    expect(mockFetch.mock.calls.some(([url]) => String(url).includes('/voice/synthesize'))).toBe(true)
  })
})
