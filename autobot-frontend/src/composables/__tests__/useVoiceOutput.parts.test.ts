// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24405: a text longer than one request may speak is read aloud in parts, in order, over the socket.

import { describe, it, expect, vi } from 'vitest'
import { ref } from 'vue'

vi.mock('@/composables/voiceTextLimit', () => ({ speechTextLimit: async () => 20, textRefused: vi.fn() }))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({ voices: ref([{ id: 'v1' }]), fetchVoices: vi.fn(), effectiveVoiceId: ref('v1') }),
}))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('en') }) }))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api', getBackendWsUrl: () => 'ws://test' }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/composables/voiceOutputNotices', () => ({
  hasVoicesAvailable: async () => true,
  notifySpeechUnavailable: vi.fn(),
  notifyTapToEnableAudio: vi.fn(),
}))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useVoiceOutput } from '../useVoiceOutput'
import { requestSpeech } from '../voiceSpeechRequest'

const sent: { type: string; text?: string; turn_language?: string }[] = []

class FakeWebSocket {
  static OPEN = 1
  static last: FakeWebSocket | null = null
  readyState = 1
  onopen: (() => void) | null = null
  constructor() {
    FakeWebSocket.last = this
    setTimeout(() => this.onopen?.(), 0)
  }
  send(frame: string) {
    sent.push(JSON.parse(frame))
  }
  close() {}
}

describe('useVoiceOutput: a long text in parts', () => {
  it('opens the connection before there is a sentence to send (#21365)', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    const { prepareSpeech, wsConnected } = useVoiceOutput()

    prepareSpeech()

    await vi.waitFor(() => expect(wsConnected.value).toBe(true))
    expect(sent).toEqual([])
  })

  it('sends each part as its own sentence, none over the limit', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    const { speakStreaming, stopSpeaking } = useVoiceOutput()

    await speakStreaming('One two. Three four. Five six.')

    expect(sent.map((frame) => [frame.type, frame.text])).toEqual([
      ['speak_sentence', 'One two. Three four.'],
      ['speak_sentence', 'Five six.'],
    ])
    stopSpeaking()
  })
})

describe("useVoiceOutput: a voice turn's language (#20113)", () => {
  it('goes with the sentence on the socket, and only when there is one', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    const { speakStreaming, stopSpeaking } = useVoiceOutput()
    sent.length = 0

    await speakStreaming('Labdien.', 'lv')
    await speakStreaming('Hello.')

    expect(sent.map((frame) => frame.turn_language)).toEqual(['lv', undefined])
    stopSpeaking()
  })

  it('goes with the HTTP form', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValueOnce({ ok: true } as Response)
    const sentence = { text: 'Labdien.', voiceId: '', language: 'lv', turnLanguage: 'lv' }

    await requestSpeech(sentence, new AbortController().signal)

    const form = vi.mocked(fetchWithAuth).mock.calls.at(-1)?.[1]?.body as FormData
    expect(form.get('turn_language')).toBe('lv')
  })
})

describe('useVoiceOutput: a stop while a long text is read over HTTP', () => {
  it('asks for no further part, also after the sentence queue took over the controller', async () => {
    const answers: ((response: Response) => void)[] = []
    const held = () => new Promise<Response>((resolve) => { answers.push(resolve) })
    const failed = { ok: false, status: 503 } as Response
    vi.mocked(fetchWithAuth).mockImplementationOnce(held).mockImplementationOnce(held).mockResolvedValue(failed)
    vi.stubGlobal('WebSocket', class {
      constructor() {
        throw new Error('no socket')
      }
    })
    const { speak, speakStreaming, stopSpeaking } = useVoiceOutput()
    stopSpeaking() // what the tests above left
    if (FakeWebSocket.last) FakeWebSocket.last.readyState = 3 // and their connection is gone

    const speaking = speak('One two. Three four. Five six.', true)
    await vi.waitFor(() => expect(answers).toHaveLength(1))
    await speakStreaming('Queued.') // no socket: it goes to the queue, which makes a controller of its own
    await vi.waitFor(() => expect(answers).toHaveLength(2))

    stopSpeaking()
    answers[0](failed)
    await speaking

    expect(fetchWithAuth).toHaveBeenCalledTimes(2)
  })
})
