// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #19866: an installation without a speech worker is said as that, on the first answer, not as a passing outage.
// The real useVoiceProfiles -> useFetchEndpoint chain runs; only the HTTP layer is mocked.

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
  default: { getServiceUrl: async () => 'http://backend' },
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

import i18n from '@/i18n'
import { useVoiceOutput } from '../useVoiceOutput'
import { useVoiceProfiles } from '../useVoiceProfiles'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

const mockFetch = fetchWithAuth as unknown as ReturnType<typeof vi.fn>

const answer = { detail: { code: 'voice.speech_not_installed' } }

describe('useVoiceOutput — no speech worker is installed', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useVoiceProfiles().voices.value = []
  })

  it('says speech output is not installed when the voice list answers so', async () => {
    mockFetch.mockImplementation(async () => new Response(JSON.stringify(answer), { status: 503 }))

    await useVoiceOutput().speak('hello', true)

    expect(mockShowToast).toHaveBeenCalledWith(i18n.global.t('voice.speechNotInstalled'), 'warning')
    expect(mockShowToast).not.toHaveBeenCalledWith(i18n.global.t('voice.speechUnavailable'), 'warning')
    expect(useVoiceProfiles().errorKey.value).toBe('voice.speechNotInstalled')
  })
})
