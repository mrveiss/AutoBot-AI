// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// What the browser may tell a realtime session: no setting of it, and no tool list (#23707).
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))
vi.mock('@/composables/useRealtimeProvider', () => ({
  shownRealtimeProvider: () => 'openai',
  realtimeProviderLookup: () => ({ shown: 'OpenAI Realtime', unusable: '', failed: false }),
  refreshRealtimeProvider: vi.fn(),
}))
vi.mock('@/utils/debugUtils', () => ({ createLogger: () => ({ debug: vi.fn(), warn: vi.fn(), error: vi.fn() }) }))
vi.mock('@/i18n', () => ({ default: { global: { t: (key: string) => key } } }))

const mockShowToast = vi.fn()
vi.mock('@autobot/ui', () => ({ useToast: () => ({ showToast: mockShowToast }) }))

const mockCallRaw = vi.fn()
vi.mock('@/utils/ApiClient', () => ({
  default: {
    // Tests see the filled-in URL, as the real client sends it
    callRaw: (method: string, path: string, init: { path?: { session_id: string } } = {}) =>
      mockCallRaw(path.replace('{session_id}', init.path?.session_id ?? ''), { method, ...init }),
  },
}))

const sent: Record<string, unknown>[] = []
const channel = {
  readyState: 'open',
  onopen: null as (() => void) | null,
  onmessage: null as ((ev: { data: string }) => void) | null,
  onclose: null,
  send: (msg: string) => sent.push(JSON.parse(msg)),
  close: vi.fn(),
}
const peer = {
  addTrack: vi.fn(),
  createDataChannel: () => channel,
  createOffer: async () => ({ sdp: 'offer-sdp', type: 'offer' }),
  setLocalDescription: async () => undefined,
  setRemoteDescription: async () => undefined,
  close: vi.fn(),
  connectionState: 'connected',
}
vi.stubGlobal('RTCPeerConnection', class { constructor() { return peer } })
vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } })
vi.stubGlobal('RTCSessionDescription', function (init: RTCSessionDescriptionInit) { return init })
vi.stubGlobal('window', { isSecureContext: true })

import { useRealtimeVoice } from '../useRealtimeVoice'
import { realtimePriceNotice } from '../realtimePriceNotice'

const TOOLS = [{ name: 'search', description: 'Search KB', parameters: { type: 'object', properties: {} } }]

function answer(headers: Record<string, string> = {}): Response {
  return new Response('v=0', { headers: { 'X-Realtime-Session-Id': 's1', ...headers } })
}

function receive(event: Record<string, unknown>): void {
  channel.onmessage?.({ data: JSON.stringify(event) })
}

describe('realtime session settings are the server\'s', () => {
  const rtv = useRealtimeVoice()

  beforeEach(() => {
    sent.length = 0
    mockShowToast.mockClear()
    mockCallRaw.mockReset().mockImplementation(async (url: string) => {
      if (url.endsWith('/voice/realtime/session')) return answer()
      return new Response(JSON.stringify(url.endsWith('/voice/realtime/tools') ? { tools: TOOLS } : {}))
    })
  })

  afterEach(() => {
    rtv.disconnect()
  })

  it('sends no session setting to the provider: not on open, not across a tool round trip', async () => {
    await rtv.connect()

    channel.onopen?.()
    receive({ type: 'response.function_call_arguments.done', call_id: 'call_1', name: 'search', arguments: '{}' })
    await vi.waitFor(() => expect(sent.length).toBeGreaterThanOrEqual(2))

    for (const message of sent) {
      expect(['conversation.item.create', 'response.create']).toContain(message.type)
      for (const setting of ['session', 'response', 'tools', 'tool_choice', 'model', 'instructions']) {
        expect(message).not.toHaveProperty(setting)
      }
    }
    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it('tells the user once when the server opened the session without tools', async () => {
    mockCallRaw.mockImplementation(async (url: string) => {
      if (url.endsWith('/voice/realtime/tools')) return new Response('{}', { status: 500 })
      return answer({ 'X-Realtime-Tools': 'unavailable' })
    })
    await rtv.connect()
    channel.onopen?.()
    await vi.waitFor(() => expect(mockCallRaw.mock.calls.map(([url]) => url)).toContain('/api/voice/realtime/tools'))

    expect(mockShowToast).toHaveBeenCalledExactlyOnceWith('llc.orgChart.canvasToolsUnavailable', 'warning')
  })

  it('reports audio, text and cached tokens apart, and a split it was not given as null (#16326)', async () => {
    await rtv.connect()
    const usage = {
      input_tokens: 40, output_tokens: 20,
      input_token_details: { audio_tokens: 30, cached_tokens: 8, cached_tokens_details: { audio_tokens: 6 } },
      output_token_details: { audio_tokens: 15 },
    }
    receive({ type: 'response.done', response: { usage } })
    receive({ type: 'response.done', response: { usage: { input_tokens: 5 } } })
    receive({ type: 'response.done', response: {} }) // no usage at all is reported too

    const bodies = mockCallRaw.mock.calls
      .filter(([url]) => String(url).endsWith('/response_done'))
      .map(([, init]) => (init as { body: unknown }).body)
    expect(bodies[0]).toMatchObject({
      audio_input_tokens: 30, audio_output_tokens: 15, cached_input_tokens: 8, cached_audio_tokens: 6,
    })
    expect(bodies[1]).toMatchObject({ audio_input_tokens: null, audio_output_tokens: null, cached_audio_tokens: 0 })
    expect(JSON.parse(JSON.stringify(bodies[1]))).not.toHaveProperty('output_tokens')
    expect(JSON.parse(JSON.stringify(bodies[2]))).not.toHaveProperty('input_tokens')
  })

  it.each(['completed', 'cancelled', 'failed', 'incomplete'])(
    'reports a %s reply with how it ended, with or without usage (#16326)',
    async (status) => {
      await rtv.connect()
      receive({ type: 'response.done', response: { status } })

      const sent = mockCallRaw.mock.calls.find(([url]) => String(url).endsWith('/response_done'))
      const body = JSON.parse(JSON.stringify((sent![1] as { body: unknown }).body))
      expect(body.status).toBe(status)
      expect(body).not.toHaveProperty('input_tokens')
    },
  )

  it('reports how an unfinished reply ended together with the usage it stated (#16326)', async () => {
    await rtv.connect()
    const usage = { input_tokens: 5, output_tokens: 2 }
    receive({ type: 'response.done', response: { status: 'cancelled', usage } })

    const sent = mockCallRaw.mock.calls.find(([url]) => String(url).endsWith('/response_done'))
    expect((sent![1] as { body: unknown }).body).toMatchObject({ status: 'cancelled', ...usage })
  })

  it('says that the session ended because its cost cannot be calculated (#16326)', async () => {
    mockCallRaw.mockImplementation(async (url: string) => {
      if (url.endsWith('/response_done')) {
        return new Response(JSON.stringify({ status: 'cap_breach', reason: 'cost_unknown' }))
      }
      return url.endsWith('/voice/realtime/session') ? answer() : new Response('{}')
    })
    await rtv.connect()
    receive({ type: 'response.done', response: { usage: {} } })

    await vi.waitFor(() => expect(rtv.disconnectReason.value).toBe('chat.voice.session.costUnknown'))
  })

  it('says that the price of the model is not known when the server refuses for that (#16326)', async () => {
    mockCallRaw.mockImplementation(async () => new Response('{}', { status: 424 }))
    await rtv.connect()

    expect(rtv.errorMessage.value).toBe('chat.voice.realtimePriceUnknown')
    expect(realtimePriceNotice.value).toBe('chat.voice.realtimePriceUnknown')
  })

  it('asks to try again, with no pricing page, when the price list cannot be read (#16326)', async () => {
    const detail = { code: 'price_list_unavailable' }
    mockCallRaw.mockImplementation(async () => new Response(JSON.stringify({ detail }), { status: 503 }))
    realtimePriceNotice.value = ''
    await rtv.connect()

    expect(rtv.errorMessage.value).toBe('chat.voice.realtimePriceListUnavailable')
    expect(realtimePriceNotice.value).toBe('')
  })
})
