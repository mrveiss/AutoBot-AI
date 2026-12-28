// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Shared fakes for the useRealtimeVoice tests (#7345).
 *
 * Each test file names the mocked modules itself and takes the module body from here:
 * vi.mock('path', async () => (await import('./realtimeVoiceHarness')).xMock)
 * Nothing mocked may be imported here.
 */

import { vi } from 'vitest'

// ─── Dependency mocks ────────────────────────────────────

export const appConfigMock = { default: { getTimeout: (key: string) => (key === 'long' ? 120000 : 1) } }

export const debugUtilsMock = {
  createLogger: () => ({ debug: vi.fn(), warn: vi.fn(), error: vi.fn() }),
}

export const mockCallRaw = vi.fn()
export const apiClientMock = {
  default: {
    // Tests see the filled-in URL, as the real client sends it
    callRaw: (method: string, path: string, init: { path?: { session_id: string } } = {}) =>
      mockCallRaw(path.replace('{session_id}', init.path?.session_id ?? ''), { method, ...init }),
  },
}

export const mockShowToast = vi.fn()
export const uiMock = { useToast: () => ({ showToast: mockShowToast }) }

export const i18nMock = { default: { global: { t: (key: string) => key } } }

export const refreshProvider = vi.fn()
export const onScreen = { id: 'openai' }
export const lookup = { shown: 'OpenAI Realtime', unusable: '', failed: false }
export const providerMock = {
  shownRealtimeProvider: () => onScreen.id,
  realtimeProviderLookup: () => lookup,
  refreshRealtimeProvider: refreshProvider,
}

// ─── Browser API mocks ───────────────────────────────────

export const sentMessages: string[] = []

// Data-channel mock — callbacks stored as plain props so triggerX helpers work
export const mockDC = {
  readyState: 'open' as RTCDataChannelState,
  onopen: null as (() => void) | null,
  onmessage: null as ((ev: { data: string }) => void) | null,
  onclose: null as (() => void) | null,
  send: vi.fn((msg: string) => sentMessages.push(msg)),
  close: vi.fn(),
}

export const mockTrack = { stop: vi.fn() }
export const mockStream = { getTracks: () => [mockTrack] }

// PeerConnection mock — stored separately so we can spy per-test
export const mockPC = {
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

export const mockPlay = vi.fn()
export const players: AudioMock[] = []
export class AudioMock {
  autoplay = false
  srcObject: unknown = null
  play = mockPlay
  pause = vi.fn()
  constructor() { players.push(this) }
}

/** Stub the browser globals. A test file calls this once, after its imports. */
export function installBrowserFakes(): void {
  vi.stubGlobal('RTCPeerConnection', RTCPeerConnectionMock)
  vi.stubGlobal('RTCSessionDescription', function RTCSessionDescriptionMock(
    init: RTCSessionDescriptionInit,
  ) { return init })
  vi.stubGlobal('navigator', {
    mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(mockStream) },
  })
  vi.stubGlobal('window', { isSecureContext: true })
  vi.stubGlobal('Audio', AudioMock)
}

// ─── Helpers ─────────────────────────────────────────────

export const remoteStream = { id: 'remote' }
export function receiveRemoteTrack(): void {
  const { ontrack } = mockPC as unknown as { ontrack: (ev: unknown) => void }
  ontrack({ streams: [remoteStream], track: {} })
}

// A getUserMedia answer the test gives later, as a permission prompt does.
export function holdMicPrompt() {
  const track = { stop: vi.fn() }
  let allow: () => void = () => {}
  ;(navigator.mediaDevices.getUserMedia as ReturnType<typeof vi.fn>).mockReturnValueOnce(
    new Promise((resolve) => { allow = () => resolve({ getTracks: () => [track] }) }),
  )
  return { track, allow: () => allow() }
}

export function postsTo(suffix: string): number {
  return mockCallRaw.mock.calls.filter(([url]) => String(url).endsWith(suffix)).length
}

export function makeJsonResponse(body: unknown, ok = true): Response {
  return {
    ok,
    status: ok ? 200 : 500,
    json: async () => body,
    // #7421: connect() reads X-Realtime-Session-Id from response headers
    headers: { get: (_name: string) => null },
  } as unknown as Response
}

export const ANSWER_SDP = 'v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\n'

// What the route really answers: SDP text, not JSON (#23697).
export function sdpResponse(sessionId = 'sess-1'): Response {
  return new Response(ANSWER_SDP, {
    status: 200,
    headers: { 'Content-Type': 'application/sdp', 'X-Realtime-Session-Id': sessionId },
  })
}

export function setFetchMock(overrides: Record<string, unknown> = {}) {
  mockCallRaw.mockImplementation(async (url: string) => {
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

/** Put every fake back to its starting answer; call it before each test. */
export function resetRealtimeFakes(): void {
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
  mockCallRaw.mockClear()
  mockPlay.mockReset().mockResolvedValue(undefined)
  players.length = 0
  ;(navigator.mediaDevices.getUserMedia as ReturnType<typeof vi.fn>)
    .mockClear()
    .mockResolvedValue(mockStream)
  setFetchMock({ tools: [] })
}
