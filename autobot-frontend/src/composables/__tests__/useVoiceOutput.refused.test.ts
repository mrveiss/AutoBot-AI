// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What a stop, a refusal and a replaced "speak" leave behind (#13299, #13766).

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

// mockReset (vitest.config.ts) wipes mockResolvedValue() between tests; vi.fn(impl) keeps its implementation.
vi.mock('@/composables/voiceOutputNotices', () => ({
  NOTICE_COOLDOWN: 30_000,
  hasVoicesAvailable: vi.fn(() => Promise.resolve(true)),
  notifyNoVoices: vi.fn(),
  notifySpeechUnavailable: vi.fn(),
  notifyTapToEnableAudio: vi.fn(),
}))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({ voices: ref([{ id: 'v1' }]), effectiveVoiceId: ref('v1') }),
}))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('en') }) }))
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: vi.fn(() => Promise.resolve({ ok: false, status: 503 })),
}))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({
  buildAuthenticatedWsSubprotocols: () => ['bearer', 'test-token'],
}))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api', getBackendWsUrl: () => 'ws://test' }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useVoiceOutput } from '../useVoiceOutput'
import { forgetSentences, handleSentenceError, nextSentenceId, sentenceSent } from '../voiceSocketSentences'

class FakeWebSocket {
  static OPEN = 1
  static last: FakeWebSocket | null = null
  readyState = 1
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  sent: { text?: string; sentence_id?: string }[] = []
  constructor() {
    FakeWebSocket.last = this
    setTimeout(() => this.onopen?.(), 0)
  }
  send(frame: string) {
    this.sent.push(JSON.parse(frame))
  }
  close() {}
}

const started: { onended: (() => void) | null }[] = []

class FakeAudioContext {
  currentTime = 0
  destination = {}
  state = 'running'
  resume = () => Promise.resolve()
  decodeAudioData = () => Promise.resolve({ duration: 1 })
  createBufferSource = () => {
    const source = {
      buffer: null as unknown,
      onended: null as (() => void) | null,
      connect() {},
      stop() {},
      start: () => void started.push(source),
    }
    return source
  }
  createGain = () => ({ gain: { value: 1 }, connect() {} })
}

function serverSend(msg: Record<string, unknown>): void {
  FakeWebSocket.last?.onmessage?.({ data: JSON.stringify(msg) })
}

function idOf(text: string): string | undefined {
  return FakeWebSocket.last?.sent.filter((frame) => frame.text === text).pop()?.sentence_id
}

function saidOverHttp(): unknown[] {
  return vi.mocked(fetchWithAuth).mock.calls.map(([, init]) => (init!.body as FormData).get('text'))
}

describe('useVoiceOutput — what a stop, a refusal and a replaced speak leave behind', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceOutput().stopSpeaking()
    vi.clearAllMocks()
    started.length = 0
  })

  it("ignores the late end of a source from before a stop, so the next reply is still speaking", async () => {
    const { speakStreaming, stopSpeaking, isSpeaking } = useVoiceOutput()
    async function play(text: string, count: number): Promise<void> {
      await speakStreaming(text)
      serverSend({ type: 'tts_audio', data: btoa('wav'), sentence_id: idOf(text) })
      await vi.waitFor(() => expect(started).toHaveLength(count))
    }
    await play('before', 1)
    stopSpeaking()
    await play('after', 2)

    started[0].onended?.()
    expect(isSpeaking.value).toBe(true)

    started[1].onended?.()
    expect(isSpeaking.value).toBe(false)
  })

  it('does not say a replaced speak again when it fails before the newer one starts', async () => {
    const { sendVoiceFrame } = useVoiceOutput()
    await sendVoiceFrame({ type: 'speak', text: 'reply A' })
    await sendVoiceFrame({ type: 'speak', text: 'reply B' })
    const [a, b] = [idOf('reply A'), idOf('reply B')]

    serverSend({ type: 'error', code: 'voice.speech_unavailable', audio_sent: false, sentence_id: a })
    serverSend({ type: 'tts_end', sentence_id: a })
    serverSend({ type: 'tts_start', text: 'reply B', sentence_id: b })
    serverSend({ type: 'tts_end', sentence_id: b })
    await new Promise((resolve) => setTimeout(resolve, 0))

    expect(saidOverHttp()).toEqual([])
  })

  it("takes an older server's refusal for the newest queued sentence, not for a speak sent after it", () => {
    forgetSentences()
    sentenceSent(nextSentenceId(), { text: 'queued', voiceId: '', language: '' })
    sentenceSent(nextSentenceId(), { text: 'spoken', voiceId: '', language: '' }, true)
    const sayAgain = vi.fn()

    handleSentenceError({ code: 'sentence_queue_full' }, sayAgain)

    expect(sayAgain.mock.calls.map(([sentence]) => sentence.text)).toEqual(['queued'])
  })

  it('says a failed sentence again only after the later ones still expected on the connection (#24543)', async () => {
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('first')
    await speakStreaming('second')
    const [first, second] = [idOf('first'), idOf('second')]
    const synthesized = () =>
      vi.mocked(fetchWithAuth).mock.calls
        .filter(([url]) => String(url).endsWith('/voice/synthesize'))
        .map(([, init]) => (init!.body as FormData).get('text'))

    serverSend({ type: 'tts_start', text: 'first', sentence_id: first })
    serverSend({ type: 'error', code: 'voice.speech_unavailable', audio_sent: false, sentence_id: first })
    serverSend({ type: 'tts_end', sentence_id: first })
    serverSend({ type: 'tts_start', text: 'second', sentence_id: second })
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(synthesized()).toEqual([])

    serverSend({ type: 'tts_end', sentence_id: second })

    await vi.waitFor(() => expect(synthesized()).toEqual(['first']))
  })
})
