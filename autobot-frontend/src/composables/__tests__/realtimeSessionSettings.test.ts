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
})
