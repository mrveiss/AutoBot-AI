// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #11802: the "no voices" notice must fire ONLY when a completed voice-list
// fetch returned zero voices. These tests drive the REAL useVoiceProfiles ->
// useFetchEndpoint -> useApiResource chain and mock only the HTTP layer
// (fetchWithAuth), so a 5xx or an abort travels the path production uses.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const mockShowToast = vi.fn()

vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({
    showToast: mockShowToast,
    toasts: { value: [] },
    removeToast: vi.fn(),
    clearAllToasts: vi.fn(),
  }),
}))

vi.mock('@/composables/usePreferences', () => ({
  usePreferences: () => ({ language: ref('en') }),
}))

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({}) }))

vi.mock('@/config/AppConfig.js', () => ({
  default: { getServiceUrl: vi.fn().mockResolvedValue('http://backend') },
}))

vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))

vi.mock('@/config/ssot-config', () => ({
  getApiBase: () => '/api',
  getBackendWsUrl: () => 'ws://test',
}))

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({
    error: vi.fn(),
    warn: vi.fn(),
    info: vi.fn(),
    debug: vi.fn(),
  }),
}))

import { useVoiceOutput } from '../useVoiceOutput'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

const mockFetch = fetchWithAuth as unknown as ReturnType<typeof vi.fn>

// The "no voices" toast is rate-limited on Date.now(); jump past the cooldown.
let _clock = 50_000_000

describe('useVoiceOutput — voice-list fetch outcome (#11802)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    _clock += 60_000
    vi.spyOn(Date, 'now').mockImplementation(() => _clock)
  })

  it('stays quiet when the voices request answers 5xx', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 503 })

    await useVoiceOutput().speak('hello', true)

    expect(mockFetch).toHaveBeenCalledTimes(1)
    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it('stays quiet when the voices request hits a network error', async () => {
    mockFetch.mockRejectedValue(new TypeError('Failed to fetch'))

    await useVoiceOutput().speak('hello', true)

    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it('stays quiet when the voices request is aborted', async () => {
    mockFetch.mockRejectedValue(
      Object.assign(new Error('aborted'), { name: 'AbortError' }),
    )

    await useVoiceOutput().speak('hello', true)

    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it('DOES notify when a completed fetch returned zero voices', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ voices: [] }),
    })

    await useVoiceOutput().speak('hello', true)

    expect(mockShowToast).toHaveBeenCalledTimes(1)
    expect(mockShowToast).toHaveBeenCalledWith(
      expect.stringContaining('Text-to-speech is not available'),
      'warning',
    )
  })
})
