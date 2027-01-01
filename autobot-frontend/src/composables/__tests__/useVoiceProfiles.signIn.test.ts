// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24543: the voice list belongs to one sign-in. Real useVoiceProfiles and useFetchEndpoint; only HTTP is mocked.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const showToast = vi.fn()
const token = ref('earlier')

vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast }),
}))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({
  buildAuthenticatedWsSubprotocols: () => ['bearer', token.value],
}))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('en') }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({}) }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: async () => 'http://backend' } }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api', getBackendWsUrl: () => 'ws://test' }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: () => undefined, warn: () => undefined, info: () => undefined, debug: () => undefined }),
}))

import { useVoiceProfiles } from '../useVoiceProfiles'
import { hasVoicesAvailable } from '../voiceOutputNotices'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

const mockFetch = vi.mocked(fetchWithAuth)
const listed = () =>
  ({ ok: true, status: 200, json: async () => ({ voices: [{ id: 'own', name: 'Own', builtin: false }] }) }) as Response

/** The next voice list is answered only when the returned function is called. */
function held(): () => void {
  let answer: () => void = () => undefined
  mockFetch.mockImplementationOnce(() => new Promise<Response>((resolve) => { answer = () => resolve(listed()) }))
  return () => answer()
}

describe('the voice list after another sign-in', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    token.value = 'earlier'
    useVoiceProfiles().voices.value = []
  })

  it('is empty, and asked for again', async () => {
    mockFetch.mockImplementation(async () => listed())
    const { voices, fetchVoices } = useVoiceProfiles()
    await fetchVoices()
    expect(voices.value).toHaveLength(1)

    token.value = 'present'

    expect(voices.value).toEqual([])
    expect(await hasVoicesAvailable()).toBe(true)
    expect(mockFetch).toHaveBeenCalledTimes(2)
  })

  it("does not take the earlier sign-in's late answer, and says nothing to the present one", async () => {
    const answer = held()
    const { voices } = useVoiceProfiles()
    const asked = hasVoicesAvailable()
    await vi.waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(1))

    token.value = 'present'
    answer()

    expect(await asked).toBe(false)
    expect(voices.value).toEqual([])
    expect(showToast).not.toHaveBeenCalled()
  })
})
