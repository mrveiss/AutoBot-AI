// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #17736: when tool output is followed by `response.create` -- once per response, after its
// `response.done` and all of its outputs, and never when that response was cancelled.
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: (key: string) => (key === 'long' ? 120000 : 1) } }))
vi.mock('@/utils/debugUtils', () => ({ createLogger: () => ({ debug: vi.fn(), warn: vi.fn(), error: vi.fn() }) }))
vi.mock('@autobot/ui', () => ({ useToast: () => ({ showToast: vi.fn() }) }))
vi.mock('@/i18n', () => ({ default: { global: { t: (key: string) => key } } }))
vi.mock('@/composables/useRealtimeProvider', () => ({
  shownRealtimeProvider: () => 'openai',
  realtimeProviderLookup: () => ({ shown: 'OpenAI Realtime', unusable: '', failed: false }),
  refreshRealtimeProvider: vi.fn(),
}))

const mockCallRaw = vi.fn()
vi.mock('@/utils/ApiClient', () => ({
  default: {
    // Tests see the filled-in URL, as the real client sends it
    callRaw: (method: string, path: string, init: { path?: { session_id: string } } = {}) =>
      mockCallRaw(path.replace('{session_id}', init.path?.session_id ?? ''), { method, ...init }),
  },
}))

const sent: { type: string; item?: { call_id: string; output: string } }[] = []
const channel = {
  readyState: 'open',
  onopen: null,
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

// Tool answers the test releases itself, by call id
const release = new Map<string, () => void>()

function receive(event: Record<string, unknown>): void {
  channel.onmessage?.({ data: JSON.stringify(event) })
}
function toolCall(callId: string, args = '{"q":"a"}'): void {
  receive({ type: 'response.function_call_arguments.done', response_id: 'resp_1',
    call_id: callId, name: 'search', arguments: args })
}
function responseDone(status: string): void {
  receive({ type: 'response.done', response: { id: 'resp_1', status } })
}
const tick = () => new Promise((r) => setTimeout(r, 0))
const types = () => sent.map((m) => m.type)
const OUTPUT = 'conversation.item.create'

describe('realtime tool turns', () => {
  const rtv = useRealtimeVoice()

  beforeEach(async () => {
    sent.length = 0
    release.clear()
    mockCallRaw.mockReset().mockImplementation(async (url: string, init?: { body?: { call_id: string } }) => {
      if (!url.endsWith('/tools/call')) {
        return new Response('v=0', { headers: { 'X-Realtime-Session-Id': 's1' } })
      }
      const { call_id: callId } = init!.body!
      return new Promise<Response>((resolve) => release.set(callId, () => resolve(new Response('{}'))))
    })
    await rtv.connect()
  })

  afterEach(() => {
    rtv.disconnect()
  })

  it.each(['completed', 'incomplete'])('continues after the output when the response is %s first', async (status) => {
    toolCall('a')
    responseDone(status)
    expect(types()).toEqual([])
    release.get('a')!()
    await tick()

    expect(types()).toEqual([OUTPUT, 'response.create'])
  })

  it('waits for response.done when the output is ready first', async () => {
    toolCall('a')
    release.get('a')!()
    await tick()
    expect(types()).toEqual([OUTPUT])

    responseDone('completed')

    expect(types()).toEqual([OUTPUT, 'response.create'])
  })

  it('sends one response.create for two calls in one response, after both outputs', async () => {
    toolCall('a')
    toolCall('b')
    release.get('a')!()
    await tick()
    responseDone('completed')
    expect(types()).toEqual([OUTPUT])
    release.get('b')!()
    await tick()

    expect(types()).toEqual([OUTPUT, OUTPUT, 'response.create'])
  })

  it.each([['valid', '{"q":"a"}'], ['empty', '']])(
    'starts no reply for a cancelled response with %s arguments',
    async (_label, args) => {
      toolCall('a', args)
      responseDone('cancelled')
      release.get('a')!()
      await tick()

      expect(types()).toEqual([OUTPUT])
    },
  )

  it.each([['completed', [OUTPUT, 'response.create']], ['cancelled', [OUTPUT]]])(
    'answers unreadable arguments with an error when the response is %s',
    (status, expected) => {
      toolCall('a', '{"q":"')
      expect(JSON.parse(sent[0].item!.output)).toHaveProperty('error')
      responseDone(status)

      expect(types()).toEqual(expected)
      expect(release.size).toBe(0)
    },
  )

  it.each([['a result', () => '{}'], ['a broken body', () => { throw new TypeError('lost') }]])(
    'sends nothing into the next call when %s arrives after a reconnect',
    async (_label, read) => {
      let arrive: () => void = () => {}
      const body = new Promise<void>((resolve) => { arrive = resolve })
      mockCallRaw.mockImplementationOnce(async () => ({ ok: true, json: () => body.then(read) }))
      toolCall('a')
      await tick() // the headers are in, the body is not
      rtv.disconnect()
      await rtv.connect()
      sent.length = 0

      arrive()
      await tick()

      expect(types()).toEqual([])
    },
  )

  it('forgets an unfinished turn on disconnect', async () => {
    toolCall('a', '{"q":"')
    rtv.disconnect()
    await rtv.connect()
    sent.length = 0

    responseDone('completed')

    expect(types()).toEqual([])
  })
})
