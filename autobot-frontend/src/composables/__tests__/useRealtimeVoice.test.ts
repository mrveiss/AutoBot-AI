// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Unit Tests for useRealtimeVoice composable (#7345)
 *
 * Covers:
 * - Mode transition (connect / disconnect)
 * - SDP exchange via mocked fetch (POST /api/voice/realtime/session)
 * - Tool registration message shape (session.update)
 * - Tool-call routing (response.function_call_arguments.done → POST tools/call)
 * - Disconnect cleanup (peer closed, tracks stopped, pending calls aborted)
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { nextTick } from 'vue'

// ─── Dependency mocks ────────────────────────────────────

vi.mock('@/config/ssot-config', () => ({
  getApiBase: () => 'http://localhost:8001/api',
}))

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), warn: vi.fn(), error: vi.fn() }),
}))

const mockFetchWithAuth = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: (...args: unknown[]) => mockFetchWithAuth(...args),
}))

const mockShowToast = vi.fn()
vi.mock('@autobot/ui', () => ({
  useToast: () => ({ showToast: mockShowToast }),
}))

vi.mock('@/i18n', () => ({
  default: { global: { t: (key: string) => key } },
}))

// ─── Browser API mocks ───────────────────────────────────

const sentMessages: string[] = []

// Data-channel mock — callbacks stored as plain props so triggerX helpers work
const mockDC = {
  readyState: 'open' as RTCDataChannelState,
  onopen: null as (() => void) | null,
  onmessage: null as ((ev: { data: string }) => void) | null,
  onclose: null as (() => void) | null,
  send: vi.fn((msg: string) => sentMessages.push(msg)),
  close: vi.fn(),
}

const mockTrack = { stop: vi.fn() }
const mockStream = { getTracks: () => [mockTrack] }

// PeerConnection mock — stored separately so we can spy per-test
const mockPC = {
  addTrack: vi.fn(),
  createDataChannel: vi.fn().mockReturnValue(mockDC),
  createOffer: vi.fn().mockResolvedValue({ sdp: 'offer-sdp', type: 'offer' as RTCSdpType }),
  setLocalDescription: vi.fn().mockResolvedValue(undefined),
  setRemoteDescription: vi.fn().mockResolvedValue(undefined),
  close: vi.fn(),
  connectionState: 'connected' as RTCPeerConnectionState,
  onconnectionstatechange: null as (() => void) | null,
}

// RTCPeerConnection must be a class (arrow fn can't be a constructor)
class RTCPeerConnectionMock {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  constructor() { return mockPC as any }
}
vi.stubGlobal('RTCPeerConnection', RTCPeerConnectionMock)
vi.stubGlobal('RTCSessionDescription', function RTCSessionDescriptionMock(
  init: RTCSessionDescriptionInit,
) { return init })
vi.stubGlobal('navigator', {
  mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(mockStream) },
})
vi.stubGlobal('window', { isSecureContext: true })

const mockPlay = vi.fn()
const players: AudioMock[] = []
class AudioMock {
  autoplay = false
  srcObject: unknown = null
  play = mockPlay
  pause = vi.fn()
  constructor() { players.push(this) }
}
vi.stubGlobal('Audio', AudioMock)

const remoteStream = { id: 'remote' }
function receiveRemoteTrack(): void {
  const { ontrack } = mockPC as unknown as { ontrack: (ev: unknown) => void }
  ontrack({ streams: [remoteStream], track: {} })
}

// A getUserMedia answer the test gives later, as a permission prompt does.
function holdMicPrompt() {
  const track = { stop: vi.fn() }
  let allow: () => void = () => {}
  ;(navigator.mediaDevices.getUserMedia as ReturnType<typeof vi.fn>).mockReturnValueOnce(
    new Promise((resolve) => { allow = () => resolve({ getTracks: () => [track] }) }),
  )
  return { track, allow: () => allow() }
}

function postsTo(suffix: string): number {
  return mockFetchWithAuth.mock.calls.filter(([url]) => String(url).endsWith(suffix)).length
}

// ─── Helpers ─────────────────────────────────────────────

function makeJsonResponse(body: unknown, ok = true): Response {
  return {
    ok,
    status: ok ? 200 : 500,
    json: async () => body,
    // #7421: connect() reads X-Realtime-Session-Id from response headers
    headers: { get: (_name: string) => null },
  } as unknown as Response
}

const ANSWER_SDP = 'v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\n'

// What the route really answers: SDP text, not JSON (#23697).
function sdpResponse(sessionId = 'sess-1'): Response {
  return new Response(ANSWER_SDP, {
    status: 200,
    headers: { 'Content-Type': 'application/sdp', 'X-Realtime-Session-Id': sessionId },
  })
}

function setFetchMock(overrides: Record<string, unknown> = {}) {
  mockFetchWithAuth.mockImplementation(async (url: string) => {
    if (url.includes('/voice/realtime/session')) {
      return sdpResponse()
    }
    if (url.includes('/voice/realtime/tools/call')) {
      return overrides['toolsCall']
        ? makeJsonResponse(overrides['toolsCall'])
        : makeJsonResponse({}, false)
    }
    if (url.includes('/voice/realtime/tools')) {
      return makeJsonResponse({ tools: overrides['tools'] ?? [] })
    }
    return makeJsonResponse({})
  })
}

// ─── Composable import ───────────────────────────────────

import { useRealtimeVoice } from '../useRealtimeVoice'

// ─── Tests ───────────────────────────────────────────────

describe('useRealtimeVoice', () => {
  let rtv: ReturnType<typeof useRealtimeVoice>

  beforeEach(() => {
    sentMessages.length = 0
    mockDC.onopen = null
    mockDC.onmessage = null
    mockDC.send.mockClear()
    mockDC.close.mockClear()
    mockPC.addTrack.mockClear()
    mockPC.createDataChannel.mockClear().mockReturnValue(mockDC)
    mockPC.createOffer.mockClear().mockResolvedValue({ sdp: 'offer-sdp', type: 'offer' as RTCSdpType })
    mockPC.setLocalDescription.mockClear().mockResolvedValue(undefined)
    mockPC.setRemoteDescription.mockClear().mockResolvedValue(undefined)
    mockPC.close.mockClear()
    mockTrack.stop.mockClear()
    mockShowToast.mockClear()
    mockFetchWithAuth.mockClear()
    mockPlay.mockReset().mockResolvedValue(undefined)
    players.length = 0
    ;(navigator.mediaDevices.getUserMedia as ReturnType<typeof vi.fn>)
      .mockClear()
      .mockResolvedValue(mockStream)
    setFetchMock({ tools: [] })
    rtv = useRealtimeVoice()
  })

  afterEach(() => {
    rtv.disconnect()
  })

  // ── Connection lifecycle ─────────────────────────────

  it('starts disconnected', () => {
    expect(rtv.connectionState.value).toBe('disconnected')
  })

  it('performs full SDP exchange on connect()', async () => {
    const connectPromise = rtv.connect()
    expect(rtv.connectionState.value).toBe('connecting')
    await connectPromise

    expect(mockPC.createOffer).toHaveBeenCalledOnce()
    expect(mockPC.setLocalDescription).toHaveBeenCalledWith(
      expect.objectContaining({ sdp: 'offer-sdp' }),
    )
    expect(mockFetchWithAuth).toHaveBeenCalledWith(
      expect.stringContaining('/voice/realtime/session'),
      expect.objectContaining({ method: 'POST' }),
    )
    expect(mockPC.setRemoteDescription).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'answer', sdp: ANSWER_SDP }),
    )
  })

  it('posts the offer as the form fields the route requires, with no forced content type', async () => {
    await rtv.connect()

    const [, init] = mockFetchWithAuth.mock.calls[0] as [string, RequestInit]
    const form = init.body as FormData
    expect(form).toBeInstanceOf(FormData)
    expect(form.get('sdp')).toBe('offer-sdp')
    expect(form.get('session')).toBe('{}')
    expect(init.headers).toBeUndefined()
  })

  it('shows an error and releases the mic and peer when the connection fails after the handshake', async () => {
    await rtv.connect()
    mockPC.connectionState = 'failed'
    mockPC.onconnectionstatechange?.()
    mockPC.connectionState = 'connected'

    expect(rtv.connectionState.value).toBe('failed')
    expect(rtv.errorMessage.value).toBe('chat.voice.connectionLabel')
    expect(mockTrack.stop).toHaveBeenCalledOnce()
    expect(mockPC.close).toHaveBeenCalledOnce()
  })

  it('sets failed state when SDP proxy returns non-200', async () => {
    mockFetchWithAuth.mockImplementation(async () => makeJsonResponse({}, false))
    await rtv.connect()
    expect(rtv.connectionState.value).toBe('failed')
    expect(rtv.errorMessage.value).toBe('chat.voice.connectionLabel')
    expect(mockTrack.stop).toHaveBeenCalledOnce()
    expect(mockPC.close).toHaveBeenCalledOnce()
  })

  it('reports a mic that cannot be opened with the existing voice text', async () => {
    ;(navigator.mediaDevices.getUserMedia as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('denied'))
    await rtv.connect()

    expect(rtv.connectionState.value).toBe('failed')
    expect(rtv.errorMessage.value).toBe('chat.voice.micRequired')
  })

  it('closes peer and stops mic tracks on disconnect()', async () => {
    await rtv.connect()
    rtv.disconnect()
    expect(mockPC.close).toHaveBeenCalledOnce()
    expect(mockTrack.stop).toHaveBeenCalledOnce()
    expect(rtv.connectionState.value).toBe('disconnected')
  })

  it('does not start a second connection when already connected', async () => {
    await rtv.connect()
    const callsBefore = mockPC.createOffer.mock.calls.length
    await rtv.connect()
    expect(mockPC.createOffer.mock.calls.length).toBe(callsBefore)
  })

  // ── Remote audio and stale attempts (#23697) ─────────

  it('plays the remote track', async () => {
    await rtv.connect()
    receiveRemoteTrack()

    expect(players).toHaveLength(1)
    expect(players[0].srcObject).toBe(remoteStream)
    expect(mockPlay).toHaveBeenCalledOnce()
  })

  it.each([
    ['disconnect', () => rtv.disconnect()],
    ['a failed ICE connection', () => {
      mockPC.connectionState = 'failed'
      mockPC.onconnectionstatechange?.()
      mockPC.connectionState = 'connected'
    }],
  ])('releases the remote audio on %s', async (_label, end) => {
    await rtv.connect()
    receiveRemoteTrack()

    end()

    expect(players[0].pause).toHaveBeenCalledOnce()
    expect(players[0].srcObject).toBeNull()
  })

  it('posts nothing and stops the mic when disconnected during the permission prompt', async () => {
    const prompt = holdMicPrompt()
    const connecting = rtv.connect()
    rtv.disconnect()

    prompt.allow()
    await connecting

    expect(prompt.track.stop).toHaveBeenCalledOnce()
    expect(mockPC.createDataChannel).not.toHaveBeenCalled()
    expect(postsTo('/voice/realtime/session')).toBe(0)
    expect(rtv.connectionState.value).toBe('disconnected')
  })

  it('leaves a newer call alone when an abandoned prompt is answered', async () => {
    const prompt = holdMicPrompt()
    const abandoned = rtv.connect()
    rtv.disconnect()
    await rtv.connect()

    prompt.allow()
    await abandoned

    expect(prompt.track.stop).toHaveBeenCalledOnce()
    expect(mockTrack.stop).not.toHaveBeenCalled()
    expect(mockPC.close).not.toHaveBeenCalled()
    expect(postsTo('/voice/realtime/session')).toBe(1)
  })

  it('ends the server session and applies no answer when disconnected during the handshake', async () => {
    let answer: () => void = () => {}
    mockFetchWithAuth.mockImplementation(async (url: string) => {
      if (!url.endsWith('/voice/realtime/session')) return makeJsonResponse({})
      return new Promise<Response>((resolve) => { answer = () => resolve(sdpResponse('sess-late')) })
    })
    const connecting = rtv.connect()
    await new Promise((r) => setTimeout(r, 20))
    rtv.disconnect()

    answer()
    await connecting

    expect(postsTo('/voice/realtime/session/sess-late/end')).toBe(1)
    expect(mockPC.setRemoteDescription).not.toHaveBeenCalled()
  })

  it('ignores a cap breach reported late for an earlier call', async () => {
    let breach: () => void = () => {}
    let sessions = 0
    mockFetchWithAuth.mockImplementation(async (url: string) => {
      if (url.endsWith('/response_done')) {
        return new Promise<Response>((resolve) => {
          breach = () => resolve(makeJsonResponse({ status: 'cap_breach', message: 'limit' }))
        })
      }
      return url.endsWith('/voice/realtime/session') ? sdpResponse(`sess-${++sessions}`) : makeJsonResponse({})
    })
    await rtv.connect()
    mockDC.onmessage?.({ data: JSON.stringify({ type: 'response.done', response: { usage: {} } }) })
    rtv.disconnect()
    await rtv.connect()
    mockPC.close.mockClear()

    breach()
    await new Promise((r) => setTimeout(r, 20))

    expect(mockPC.close).not.toHaveBeenCalled()
  })

  // ── Tool registration ────────────────────────────────

  it('sends session.update with correct tool shape when data channel opens', async () => {
    const tools = [
      { name: 'search', description: 'Search KB', parameters: { type: 'object', properties: {} } },
    ]
    setFetchMock({ tools })

    await rtv.connect()

    // Simulate browser firing the datachannel open event
    mockDC.onopen?.()
    await nextTick()
    await new Promise((r) => setTimeout(r, 20))

    const raw = sentMessages.find((m) => {
      try { return (JSON.parse(m) as { type: string }).type === 'session.update' } catch { return false }
    })
    expect(raw).toBeDefined()
    const msg = JSON.parse(raw!) as { session: { tools: Array<{ name: string; type: string }> } }
    // The provider rejects a session.update without its session type.
    expect((msg.session as unknown as { type: string }).type).toBe('realtime')
    expect(msg.session.tools).toHaveLength(1)
    expect(msg.session.tools[0]).toMatchObject({ type: 'function', name: 'search', description: 'Search KB' })
  })

  it('skips session.update without a failure notice when no tools are configured', async () => {
    setFetchMock({ tools: [] })
    await rtv.connect()
    mockDC.onopen?.()
    await nextTick()
    await new Promise((r) => setTimeout(r, 20))

    const raw = sentMessages.find((m) => {
      try { return (JSON.parse(m) as { type: string }).type === 'session.update' } catch { return false }
    })
    expect(raw).toBeUndefined()
    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it.each([
    ['an HTTP error', async () => makeJsonResponse({}, false)],
    ['a network error', async () => { throw new TypeError('network down') }],
  ])('tells the user and registers nothing when the tool request hits %s', async (_label, toolsFetch) => {
    mockFetchWithAuth.mockImplementation(async (url: string) => {
      if (url.includes('/voice/realtime/tools')) return toolsFetch()
      return sdpResponse()
    })
    await rtv.connect()
    mockDC.onopen?.()
    await new Promise((r) => setTimeout(r, 20))

    expect(mockShowToast).toHaveBeenCalledWith('llc.orgChart.canvasToolsUnavailable', 'warning')
    expect(sentMessages).toHaveLength(0)
    expect(rtv.connectionState.value).not.toBe('failed')
  })

  // ── Tool-call routing ────────────────────────────────

  it('dispatches tool call to backend and returns result via data channel', async () => {
    setFetchMock({ tools: [], toolsCall: { answer: 42 } })
    await rtv.connect()

    mockDC.onmessage?.({ data: JSON.stringify({
      type: 'response.function_call_arguments.done',
      call_id: 'call_abc',
      name: 'search',
      arguments: '{"query":"hello"}',
    }) })
    await nextTick()
    await new Promise((r) => setTimeout(r, 20))

    expect(mockFetchWithAuth).toHaveBeenCalledWith(
      expect.stringContaining('/voice/realtime/tools/call'),
      expect.objectContaining({
        method: 'POST',
        body: expect.stringContaining('call_abc'),
      }),
    )
    const raw = sentMessages.find((m) => {
      try { return (JSON.parse(m) as { type: string }).type === 'conversation.item.create' } catch { return false }
    })
    expect(raw).toBeDefined()
    const out = JSON.parse(raw!) as { item: { type: string; call_id: string; output: string } }
    expect(out.item).toMatchObject({ type: 'function_call_output', call_id: 'call_abc' })
    expect(JSON.parse(out.item.output)).toEqual({ answer: 42 })
  })

  it('sends object arguments and the session id with a tool call', async () => {
    mockFetchWithAuth.mockImplementation(async (url: string) =>
      url.includes('/tools/call') ? makeJsonResponse({}) : sdpResponse('sess-9'),
    )
    await rtv.connect()

    mockDC.onmessage?.({ data: JSON.stringify({
      type: 'response.function_call_arguments.done',
      call_id: 'call_abc',
      name: 'search',
      arguments: '{"query":"hello"}',
    }) })
    await new Promise((r) => setTimeout(r, 20))

    const call = mockFetchWithAuth.mock.calls.find(([url]) => String(url).includes('/tools/call'))
    expect(JSON.parse((call![1] as { body: string }).body)).toMatchObject({
      arguments: { query: 'hello' },
      session_id: 'sess-9',
    })
  })

  function receiveUnreadableCall(): void {
    mockDC.onmessage?.({ data: JSON.stringify({
      type: 'response.function_call_arguments.done',
      response_id: 'resp_1',
      call_id: 'call_bad',
      name: 'search',
      arguments: '{"query":"hel',
    }) })
  }

  function finishResponse(status: string): void {
    mockDC.onmessage?.({ data: JSON.stringify({ type: 'response.done', response: { id: 'resp_1', status } }) })
  }

  function sent() {
    return sentMessages.map((m) => JSON.parse(m) as { type: string; item?: { output: string } })
  }

  it.each(['completed', 'incomplete'])(
    'answers unreadable tool arguments with an error and continues once the response is %s',
    async (status) => {
      await rtv.connect()
      receiveUnreadableCall()

      expect(sent().map((m) => m.type)).toEqual(['conversation.item.create'])
      expect(JSON.parse(sent()[0].item!.output)).toHaveProperty('error')
      finishResponse(status)
      expect(sent().map((m) => m.type)).toEqual(['conversation.item.create', 'response.create'])
      expect(postsTo('/tools/call')).toBe(0)
    },
  )

  it('starts no reply when the response holding the truncated arguments was cancelled', async () => {
    await rtv.connect()
    receiveUnreadableCall()

    finishResponse('cancelled')

    expect(sent().map((m) => m.type)).toEqual(['conversation.item.create'])
  })

  it('drops a tool-list failure that belongs to an earlier call', async () => {
    let failEarlier: () => void = () => {}
    mockFetchWithAuth.mockImplementation(async (url: string) => {
      if (!url.includes('/voice/realtime/tools')) return sdpResponse()
      return new Promise<Response>((_, reject) => { failEarlier = () => reject(new TypeError('late')) })
    })
    await rtv.connect()
    mockDC.onopen?.()
    rtv.disconnect()
    mockPC.createDataChannel.mockReturnValue({ ...mockDC })
    await rtv.connect()

    failEarlier()
    await new Promise((r) => setTimeout(r, 20))

    expect(mockShowToast).not.toHaveBeenCalled()
  })

  it('sends error output when tool call backend returns non-200', async () => {
    setFetchMock({ tools: [] })
    // toolsCall not set → defaults to non-200 in setFetchMock
    await rtv.connect()

    mockDC.onmessage?.({ data: JSON.stringify({
      type: 'response.function_call_arguments.done',
      call_id: 'call_err',
      name: 'search',
      arguments: '{}',
    }) })
    await nextTick()
    await new Promise((r) => setTimeout(r, 20))

    const raw = sentMessages.find((m) => {
      try {
        const p = JSON.parse(m) as { item?: { output?: string } }
        return typeof p.item?.output === 'string' && p.item.output.includes('error')
      } catch { return false }
    })
    expect(raw).toBeDefined()
  })

  it('ignores non-JSON and unknown event types without throwing', async () => {
    await rtv.connect()
    expect(() => {
      mockDC.onmessage?.({ data: 'not-json' })
      mockDC.onmessage?.({ data: JSON.stringify({ type: 'session.created' }) })
    }).not.toThrow()
  })

  // ── Disconnect cleanup ───────────────────────────────

  it('aborts in-flight tool calls when disconnected', async () => {
    let capturedSignal: AbortSignal | undefined
    mockFetchWithAuth.mockImplementation(async (url: string, opts: { signal?: AbortSignal }) => {
      if (url.includes('/voice/realtime/tools/call')) {
        capturedSignal = opts.signal
        return new Promise<Response>((_, reject) => {
          opts.signal?.addEventListener('abort', () =>
            reject(new DOMException('Aborted', 'AbortError')),
          )
        })
      }
      if (url.includes('/voice/realtime/session')) return sdpResponse()
      return makeJsonResponse({ tools: [] })
    })

    await rtv.connect()

    mockDC.onmessage?.({ data: JSON.stringify({
      type: 'response.function_call_arguments.done',
      call_id: 'call_slow',
      name: 'slow_fn',
      arguments: '{}',
    }) })
    await nextTick()

    rtv.disconnect()
    expect(capturedSignal?.aborted).toBe(true)
  })
})
