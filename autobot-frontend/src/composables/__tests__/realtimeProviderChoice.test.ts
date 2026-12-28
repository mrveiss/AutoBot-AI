// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * useRealtimeVoice names the provider shown on screen, and says why when it sends nothing (#23708).
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import {
  mockCallRaw,
  refreshProvider,
  onScreen,
  lookup,
  installBrowserFakes,
  resetRealtimeFakes,
} from './realtimeVoiceHarness'
import { useRealtimeVoice } from '../useRealtimeVoice'

vi.mock('@/config/AppConfig.js', async () => (await import('./realtimeVoiceHarness')).appConfigMock)
vi.mock('@/utils/debugUtils', async () => (await import('./realtimeVoiceHarness')).debugUtilsMock)
vi.mock('@/utils/ApiClient', async () => (await import('./realtimeVoiceHarness')).apiClientMock)
vi.mock('@autobot/ui', async () => (await import('./realtimeVoiceHarness')).uiMock)
vi.mock('@/i18n', async () => (await import('./realtimeVoiceHarness')).i18nMock)
vi.mock('@/composables/useRealtimeProvider', async () => (await import('./realtimeVoiceHarness')).providerMock)

installBrowserFakes()

describe('useRealtimeVoice: which provider it may send to (#23708)', () => {
  let rtv: ReturnType<typeof useRealtimeVoice>

  beforeEach(() => {
    resetRealtimeFakes()
    rtv = useRealtimeVoice()
  })

  afterEach(() => {
    rtv.disconnect()
  })

  it('asks again which provider is chosen when the server refuses the one shown', async () => {
    refreshProvider.mockClear()
    mockCallRaw.mockImplementation(async () => new Response('{}', { status: 409 }))
    await rtv.connect()

    expect(rtv.connectionState.value).toBe('failed')
    expect(refreshProvider).toHaveBeenCalledOnce()
    expect(rtv.errorMessage.value).toBe('chat.voice.realtimeProviderChanged')
  })

  it('sends the provider that was on screen when the call was started', async () => {
    mockCallRaw.mockClear()
    mockCallRaw.mockImplementation(async () => new Response('{}', { status: 500 }))
    const connecting = rtv.connect()
    onScreen.id = 'another'
    await connecting
    onScreen.id = 'openai'

    const [, , init] = mockCallRaw.mock.calls[0] as [string, string, { body: FormData }]
    expect(init.body.get('provider')).toBe('openai')
  })

  it('sends nothing while no provider is on screen: it loads the list and names it', async () => {
    refreshProvider.mockClear()
    mockCallRaw.mockClear()
    onScreen.id = ''
    await rtv.connect()
    onScreen.id = 'openai'

    expect(mockCallRaw).not.toHaveBeenCalled()
    expect(refreshProvider).toHaveBeenCalledOnce()
    expect(rtv.errorMessage.value).toBe('chat.voice.realtimeProviderNamed')
  })

  it.each([
    ['the list cannot be loaded', { shown: '', unusable: '', failed: true }, 'chat.voice.realtimeListUnavailable'],
    ['the chosen one cannot be used', { shown: '', unusable: 'X', failed: false }, 'chat.voice.realtimeUnavailableFor'],
    ['nothing is chosen', { shown: '', unusable: '', failed: false }, 'chat.voice.realtimeNotShown'],
  ])('says why no provider is named: %s', async (_case, found, text) => {
    const usual = { ...lookup }
    Object.assign(lookup, found)
    onScreen.id = ''
    await rtv.connect()
    onScreen.id = 'openai'
    Object.assign(lookup, usual)

    expect(rtv.errorMessage.value).toBe(text)
  })
})
