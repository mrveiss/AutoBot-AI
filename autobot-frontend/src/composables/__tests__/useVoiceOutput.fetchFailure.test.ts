// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #11802: the "no voices" notice must fire ONLY when a completed voice-list
// fetch returned zero voices. These tests drive the REAL useVoiceProfiles ->
// useFetchEndpoint -> useApiResource chain and mock only the HTTP layer
// (fetchWithAuth), so a 5xx or an abort travels the path production uses.

import { describe, it, expect, vi, beforeAll, beforeEach } from 'vitest'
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

vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))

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

import i18n, { loadLocaleMessages } from '@/i18n'
import { useVoiceOutput } from '../useVoiceOutput'
import { useVoiceProfiles } from '../useVoiceProfiles'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

const mockFetch = fetchWithAuth as unknown as ReturnType<typeof vi.fn>

// The "no voices" toast is rate-limited on Date.now(); jump past the cooldown.
let _clock = 50_000_000

// The assertions read the English text, and no locale is loaded until asked for.
beforeAll(async () => {
  await loadLocaleMessages('en')
})

describe('useVoiceOutput — voice-list fetch outcome (#11802)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    _clock += 3_600_000 // each test is a scene of its own, far from the last one's failures (#24149)
    // voices is a module-level singleton shared by every test in this file.
    useVoiceProfiles().voices.value = []
    vi.spyOn(Date, 'now').mockImplementation(() => _clock)
  })

  it('stays quiet when the voices request answers 5xx', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 503 })

    await useVoiceOutput().speak('hello', true)

    expect(mockFetch).toHaveBeenCalledTimes(1)
    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it('says speech is not available when the voice list keeps failing (#24149)', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 503 })

    await useVoiceOutput().speak('first', true)
    await useVoiceOutput().speak('second', true)
    await useVoiceOutput().speak('third', true)

    expect(mockShowToast).toHaveBeenCalledTimes(1)
    expect(mockShowToast).toHaveBeenCalledWith(i18n.global.t('voice.speechUnavailable'), 'warning')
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

    const outcome = await useVoiceProfiles().fetchVoices()
    await useVoiceOutput().speak('hello', true)

    expect(outcome).toMatchObject({ ok: false, aborted: true })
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

  it('stays quiet and reports a failed outcome when a 200 lacks a voices list', async () => {
    mockFetch.mockResolvedValue({ ok: true, status: 200, json: async () => ({}) })

    const outcome = await useVoiceProfiles().fetchVoices()
    await useVoiceOutput().speak('hello', true)

    expect(outcome).toMatchObject({ ok: false, aborted: false })
    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it('stays quiet when the voice check is superseded by a newer fetch', async () => {
    mockFetch.mockImplementationOnce(
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) => {
          init.signal?.addEventListener('abort', () =>
            reject(Object.assign(new Error('aborted'), { name: 'AbortError' })),
          )
        }),
    )
    mockFetch.mockImplementation(async (url: string) =>
      url.endsWith('/api/voice/voices')
        ? { ok: true, status: 200, json: async () => ({ voices: [{ id: 'v1' }] }) }
        : { ok: false, status: 500 },
    )

    const speaking = useVoiceOutput().speak('hello', true)
    await vi.waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(1))
    const newer = await useVoiceProfiles().fetchVoices()
    await speaking

    expect(newer).toEqual({ ok: true })
    const noVoices = expect.stringContaining('Text-to-speech is not available')
    expect(mockShowToast).not.toHaveBeenCalledWith(noVoices, 'warning')
  })

  it('stays quiet after a failure, then a successful retry with voices', async () => {
    mockFetch.mockResolvedValueOnce({ ok: false, status: 503 })
    await useVoiceOutput().speak('first', true)

    mockFetch.mockImplementation(async (url: string) =>
      url.endsWith('/api/voice/voices')
        ? { ok: true, status: 200, json: async () => ({ voices: [{ id: 'v1' }] }) }
        : { ok: false, status: 500 },
    )
    await useVoiceOutput().speak('second', true)

    expect(useVoiceProfiles().voices.value).toHaveLength(1)
    const noVoices = expect.stringContaining('Text-to-speech is not available')
    expect(mockShowToast).not.toHaveBeenCalledWith(noVoices, 'warning')
  })
})
