// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #13299: the server's error frame for one sentence used to be logged only, so the sentence was silent.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const { mockUnavailable } = vi.hoisted(() => ({ mockUnavailable: vi.fn() }))

vi.mock('@/composables/voiceOutputNotices', () => ({
  NOTICE_COOLDOWN: 30_000,
  hasVoicesAvailable: vi.fn().mockResolvedValue(true),
  notifyNoVoices: vi.fn(),
  notifySpeechUnavailable: mockUnavailable,
}))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({ voices: ref([{ id: 'v1' }]), effectiveVoiceId: ref('v1') }),
}))
vi.mock('@/composables/usePreferences', () => ({
  usePreferences: () => ({ language: ref('en') }),
}))
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: vi.fn().mockResolvedValue({ ok: false, status: 503 }),
}))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({
  buildAuthenticatedWsSubprotocols: () => ['bearer', 'test-token'],
}))
vi.mock('@/config/ssot-config', () => ({
  getApiBase: () => '/api',
  getBackendWsUrl: () => 'ws://test',
}))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useVoiceOutput } from '../useVoiceOutput'

class FakeWebSocket {
  static OPEN = 1
  static last: FakeWebSocket | null = null
  readyState = 1
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  constructor() {
    FakeWebSocket.last = this
    setTimeout(() => this.onopen?.(), 0)
  }
  sent: { text?: string; sentence_id?: string }[] = []
  send(frame: string) {
    this.sent.push(JSON.parse(frame))
  }
  close() {}
}

function serverSend(msg: Record<string, unknown>): void {
  FakeWebSocket.last?.onmessage?.({ data: JSON.stringify(msg) })
}

/** The texts asked for over HTTP, in order. */
function saidOverHttp(): unknown[] {
  return vi.mocked(fetchWithAuth).mock.calls.map(([, init]) => (init!.body as FormData).get('text'))
}

/** The id the latest frame for *text* was sent with, as the server echoes it. */
function idOf(text: string): string | undefined {
  return FakeWebSocket.last?.sent.filter((frame) => frame.text === text).pop()?.sentence_id
}

function fails(text: string, audioSent: boolean, id = idOf(text)): void {
  serverSend({ type: 'tts_start', text, sentence_id: id })
  serverSend({ type: 'error', code: 'voice.speech_unavailable', text, audio_sent: audioSent, sentence_id: id })
  serverSend({ type: 'tts_end', sentence_id: id })
}

/** One fake for the file: the composable keeps the first context it makes. */
const audio = {
  state: 'running',
  started: vi.fn(),
  decode: (): Promise<{ duration: number }> => Promise.resolve({ duration: 1 }),
}

class FakeAudioContext {
  currentTime = 0
  destination = {}
  get state() {
    return audio.state
  }
  // While the browser blocks sound, resume() does not settle
  resume = () => (audio.state === 'running' ? Promise.resolve() : new Promise<void>(() => {}))
  decodeAudioData = () => audio.decode()
  createBufferSource = () => ({ connect() {}, start: audio.started, stop() {}, onended: null })
  createGain = () => ({ gain: { value: 1 }, connect() {} })
}

/** The server speaks *text*: its start, one chunk and its end. */
function spoken(text: string): void {
  const id = idOf(text)
  serverSend({ type: 'tts_start', text, sentence_id: id })
  serverSend({ type: 'tts_audio', data: btoa('wav'), sentence_id: id })
  serverSend({ type: 'tts_end', sentence_id: id })
}

describe('useVoiceOutput — a sentence the server could not speak (#13299)', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceOutput().stopSpeaking()
    vi.clearAllMocks()
    audio.state = 'running'
    audio.decode = () => Promise.resolve({ duration: 1 })
  })

  it('is said over HTTP after the sentences already sent, with what came later behind it', async () => {
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('one')
    await speakStreaming('two')

    fails('one', false)
    await speakStreaming('three')
    expect(saidOverHttp()).toEqual([])

    serverSend({ type: 'tts_start', text: 'two', sentence_id: idOf('two') })
    serverSend({ type: 'tts_end', sentence_id: idOf('two') })

    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['one', 'three']))
    expect(mockUnavailable).toHaveBeenCalled() // the second attempt failed too, and that is said
  })

  it('says nothing for a sentence sent before the last stop', async () => {
    await useVoiceOutput().speakStreaming('old')
    useVoiceOutput().stopSpeaking()

    fails('old', false)
    fails('old', true)

    expect(saidOverHttp()).toEqual([])
    expect(mockUnavailable).not.toHaveBeenCalled()
  })

  it('keeps the frame of a failed sentence from subscribers, so no banner stands beside the retry', async () => {
    const heard: unknown[] = []
    const stop = useVoiceOutput().subscribeVoiceMessages((msg: { type?: string }) => heard.push(msg.type))
    await useVoiceOutput().speakStreaming('quiet')

    fails('quiet', false)
    serverSend({ type: 'error', message: 'another failure' })
    stop()

    expect(heard).toEqual(['tts_start', 'tts_end', 'error'])
  })

  it('reports a sentence that broke off after some audio, and does not repeat it', async () => {
    await useVoiceOutput().speakStreaming('cut')

    fails('cut', true)

    expect(mockUnavailable).toHaveBeenCalledTimes(1)
    expect(saidOverHttp()).toEqual([])
  })

  it('takes a late failure of a stopped sentence for that one, not for a new one with the same words', async () => {
    const { speakStreaming, stopSpeaking } = useVoiceOutput()
    await speakStreaming('Yes.')
    const old = idOf('Yes.')
    stopSpeaking()
    await speakStreaming('Yes.')

    fails('Yes.', false, old)

    expect(saidOverHttp()).toEqual([])
    expect(mockUnavailable).not.toHaveBeenCalled()
  })

  it('drops the sentence that was refused, not the newest one', async () => {
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('refused')
    await speakStreaming('kept')

    serverSend({ type: 'error', code: 'sentence_queue_full', sentence_id: idOf('refused') })
    fails('kept', false)

    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['kept']))
  })

  it.each([
    ['no audio at all', new Uint8Array([0, 0, 0, 0]), false],
    ['a body cut inside a frame', new Uint8Array([0, 0, 0, 9, 1]), false],
    ['a connection that fails after the headers', null, true],
  ])('says so when the second attempt brings %s', async (_name, bytes, breaks) => {
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        if (breaks) return controller.error(new TypeError('network error'))
        controller.enqueue(bytes as Uint8Array)
        controller.close()
      },
    })
    const headers = { get: () => 'length-prefixed-wav' }
    vi.mocked(fetchWithAuth).mockResolvedValueOnce({ ok: true, status: 200, headers, body } as unknown as Response)
    await useVoiceOutput().speakStreaming('again')

    fails('again', false)

    await vi.waitFor(() => expect(mockUnavailable).toHaveBeenCalledTimes(1))
  })

  it('asks for the second attempt only once the audio before it is on the timeline', async () => {
    let decoded: () => void = () => {}
    audio.decode = () => new Promise((resolve) => (decoded = () => resolve({ duration: 1 })))
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('first')
    await speakStreaming('second')

    fails('first', false)
    spoken('second')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(saidOverHttp()).toEqual([])

    decoded()

    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['first']))
    expect(audio.started).toHaveBeenCalledTimes(1)
  })

  it('goes back to the socket after a stop while sound is blocked', async () => {
    audio.state = 'suspended'
    const { speakStreaming, stopSpeaking } = useVoiceOutput()
    await speakStreaming('blocked first')
    await speakStreaming('blocked second')
    fails('blocked first', false)
    spoken('blocked second') // its chunk waits for resume(), and the second attempt waits for the chunk

    stopSpeaking()
    audio.state = 'running'
    await speakStreaming('after the stop')

    expect(idOf('after the stop')).toBeDefined()
    spoken('after the stop')
    await vi.waitFor(() => expect(audio.started).toHaveBeenCalledTimes(1))
    expect(saidOverHttp()).toEqual([])

    await speakStreaming('retried')
    fails('retried', false)
    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['retried']))
  })
})
