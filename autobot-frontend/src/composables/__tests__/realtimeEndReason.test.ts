// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * How a call that closed on its own is shown (#24418): the limit text only on the server's word,
 * a lost connection otherwise.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'

import {
  mockCallRaw,
  mockDC,
  mockPC,
  mockTrack,
  installBrowserFakes,
  makeJsonResponse,
  sdpResponse,
  postsTo,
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

const LIMIT = 'chat.voice.session.sessionLimit'
const LOST = 'chat.voice.realtimeUnavailable'

// `ending` answers the question how the session ended; `usage` answers a usage report; a call opened now
// gets the session id `opens`
function serve(ending: () => Promise<Response>, usage?: Promise<Response>, opens = 'sess-1'): void {
  mockCallRaw.mockImplementation(async (url: string) => {
    if (url.endsWith('/end_reason')) return ending()
    if (url.endsWith('/response_done') && usage) return usage
    if (url.endsWith('/voice/realtime/session')) return sdpResponse(opens)
    return makeJsonResponse({ tools: [] })
  })
}

const says = (reason: string | null) => async () => makeJsonResponse({ reason })

function held() {
  let answer: (res: Response) => void = () => {}
  const promise = new Promise<Response>((resolve) => { answer = resolve })
  return { promise, answer }
}

const closings = {
  'the data channel closes': () => mockDC.onclose?.(),
  'the connection fails': () => {
    mockPC.connectionState = 'failed'
    mockPC.onconnectionstatechange?.()
  },
  'the connection closes': () => {
    mockPC.connectionState = 'closed'
    mockPC.onconnectionstatechange?.()
  },
}

describe('a realtime call that closed on its own', () => {
  let rtv: ReturnType<typeof useRealtimeVoice>

  beforeEach(() => {
    resetRealtimeFakes()
    rtv = useRealtimeVoice()
  })

  afterEach(() => {
    rtv.disconnect()
  })

  it.each(Object.entries(closings))('shows the limit text when the server says so: %s', async (_name, close) => {
    serve(says('duration_cap'))
    await rtv.connect()
    close()
    await flushPromises()

    expect(rtv.disconnectReason.value).toBe(LIMIT)
    expect(rtv.connectionState.value).toBe('disconnected')
    expect(rtv.errorMessage.value).toBe('')
    expect(postsTo('/sess-1/end_reason')).toBe(1)
    expect(mockTrack.stop).toHaveBeenCalledOnce()
  })

  it.each([
    ['no reason', says(null)],
    ['a code it does not know', says('something_else')],
    ['a refused request', async () => makeJsonResponse({ reason: 'duration_cap' }, false)],
    ['a failed request', async () => { throw new Error('offline') }],
    ['no answer', () => new Promise<Response>(() => {})],
  ])('shows a lost connection for %s', async (_name, ending) => {
    serve(ending)
    await rtv.connect()
    closings['the data channel closes']()
    await flushPromises()

    expect(rtv.disconnectReason.value).toBeNull()
    expect(rtv.connectionState.value).toBe('failed')
    expect(rtv.errorMessage.value).toBe(LOST)
  })

  it('does not give a new call the old call\'s reason', async () => {
    const old = held()
    serve(() => old.promise)
    await rtv.connect()
    closings['the data channel closes']()
    await rtv.connect()
    old.answer(makeJsonResponse({ reason: 'duration_cap' }))
    await flushPromises()

    expect(rtv.disconnectReason.value).toBeNull()
    expect(rtv.errorMessage.value).toBe('')
    expect(rtv.connectionState.value).not.toBe('disconnected')
  })

  it('does not let a late usage answer about the old call end the new one', async () => {
    const report = held()
    serve(says(null), report.promise)
    await rtv.connect()
    mockDC.onmessage?.({ data: JSON.stringify({ type: 'response.done', response: {} }) })
    closings['the data channel closes']()
    serve(says(null), report.promise, 'sess-2')
    await rtv.connect()
    report.answer(makeJsonResponse({ status: 'cap_breach', reason: 'duration_cap' }))
    await flushPromises()

    expect(rtv.disconnectReason.value).toBeNull()
    expect(rtv.errorMessage.value).toBe('')
    expect(rtv.connectionState.value).not.toBe('disconnected')
    expect(postsTo('/sess-2/end')).toBe(0)
  })

  it('asks nothing when the person ends the call', async () => {
    serve(says('duration_cap'))
    await rtv.connect()
    rtv.disconnect()
    closings['the data channel closes']()
    await flushPromises()

    expect(postsTo('/end_reason')).toBe(0)
    expect(rtv.disconnectReason.value).toBeNull()
  })

  it('still shows a usage report\'s limit when the call closed before the report was answered', async () => {
    const report = held()
    serve(says(null), report.promise)
    await rtv.connect()
    mockDC.onmessage?.({ data: JSON.stringify({ type: 'response.done', response: {} }) })
    closings['the data channel closes']()
    report.answer(makeJsonResponse({ status: 'cap_breach', reason: 'cost_unknown' }))
    await flushPromises()

    expect(rtv.disconnectReason.value).toBe('chat.voice.session.costUnknown')
    expect(rtv.connectionState.value).toBe('disconnected')
  })
})
