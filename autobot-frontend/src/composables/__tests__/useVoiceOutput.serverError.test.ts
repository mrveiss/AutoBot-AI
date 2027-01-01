// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #13299: the server's error frame for one sentence used to be logged only, so the sentence was silent.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { ref } from 'vue'

const { mockUnavailable, chosen } = vi.hoisted(() => ({
  mockUnavailable: vi.fn(),
  chosen: { voice: 'v1', language: 'en' },
}))

// mockReset (vitest.config.ts) wipes mockResolvedValue() between tests; vi.fn(impl) keeps its implementation.
vi.mock('@/composables/voiceOutputNotices', () => ({
  NOTICE_COOLDOWN: 30_000,
  hasVoicesAvailable: vi.fn(() => Promise.resolve(true)),
  notifyNoVoices: vi.fn(),
  notifySpeechUnavailable: mockUnavailable,
  notifyTapToEnableAudio: vi.fn(),
}))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({ voices: ref([{ id: 'v1' }]), effectiveVoiceId: ref(chosen.voice) }),
}))
vi.mock('@/composables/usePreferences', () => ({
  usePreferences: () => ({ language: ref(chosen.language) }),
}))
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: vi.fn(() => Promise.resolve({ ok: false, status: 503 })),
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
import {
  forgetSentences,
  handleSentenceError,
  nextSentenceId,
  sentenceEnded,
  sentenceSent,
  sentencesAwaited,
  wantsAudio,
} from '../voiceSocketSentences'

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
  onclose: (() => void) | null = null
  onerror: ((e: unknown) => void) | null = null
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

/** The voice and language of each request made over HTTP. */
function askedOverHttpAs(): unknown[] {
  return vi.mocked(fetchWithAuth).mock.calls.map(([, init]) => {
    const form = init!.body as FormData
    return [form.get('voice_id'), form.get('language')]
  })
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
  createBufferSource = () => ({ buffer: null as unknown, connect() {}, start: audio.started, stop() {}, onended: null })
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

  it('says the refused sentence over HTTP, and no banner stands beside it', async () => {
    const heard: unknown[] = []
    const stop = useVoiceOutput().subscribeVoiceMessages((msg: { type?: string }) => heard.push(msg.type))
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('refused')
    await speakStreaming('kept')

    serverSend({ type: 'error', code: 'sentence_queue_full', sentence_id: idOf('refused') })
    fails('kept', false)
    stop()

    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['refused', 'kept']))
    expect(heard).not.toContain('error')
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

describe('useVoiceOutput — what a stop, a late answer and a slow decode leave behind (#13766)', () => {
  const tick = () => new Promise((resolve) => setTimeout(resolve, 0))

  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceOutput().stopSpeaking()
    vi.clearAllMocks()
    audio.state = 'running'
    audio.decode = () => Promise.resolve({ duration: 1 })
  })

  it('drops audio that arrives after its sentence was stopped', async () => {
    await useVoiceOutput().speakStreaming('stopped')
    const id = idOf('stopped')
    useVoiceOutput().stopSpeaking()

    serverSend({ type: 'tts_audio', data: btoa('wav'), sentence_id: id })
    await tick()

    expect(audio.started).not.toHaveBeenCalled()
  })

  it.each([
    ['speakStreaming', () => useVoiceOutput().speakStreaming('before')],
    ['speak', () => useVoiceOutput().speak('before', true)],
    ['sendVoiceFrame', () => useVoiceOutput().sendVoiceFrame({ type: 'speak', text: 'before' })],
  ])('says nothing that %s was asked before a stop', async (_name, ask) => {
    const asked = ask()
    useVoiceOutput().stopSpeaking()
    await asked

    expect(idOf('before')).toBeUndefined()
    expect(saidOverHttp()).toEqual([])
  })

  it('puts two chunks on the timeline in the order they arrived, and passes one that cannot be decoded', async () => {
    const decodes: { done: (duration: number) => void; fail: () => void }[] = []
    audio.decode = () =>
      new Promise((resolve, reject) =>
        decodes.push({ done: (duration) => resolve({ duration }), fail: () => reject(new Error('bad chunk')) }),
      )
    await useVoiceOutput().speakStreaming('ordered')
    const id = idOf('ordered')
    for (let i = 0; i < 3; i++) serverSend({ type: 'tts_audio', data: btoa('wav'), sentence_id: id })

    decodes[2].done(3)
    decodes[1].done(2)
    await tick()
    expect(audio.started).not.toHaveBeenCalled()
    decodes[0].fail()

    await vi.waitFor(() => expect(audio.started).toHaveBeenCalledTimes(2))
    const played = audio.started.mock.contexts.map((source) => (source as { buffer: { duration: number } }).buffer)
    expect(played.map((buffer) => buffer.duration)).toEqual([2, 3])
  })

  it('says so when a one-off speak() is answered with an error', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValueOnce({ ok: false, status: 500 } as Response)

    await useVoiceOutput().speak('one off', true)

    expect(mockUnavailable).toHaveBeenCalledTimes(1)
  })

  it('settles the oldest sentence on an end without an id, and the newest on such a refusal', () => {
    forgetSentences()
    const [first, second] = [nextSentenceId(), nextSentenceId()]
    sentenceSent(first, { text: 'one', voiceId: '', language: '' })
    sentenceSent(second, { text: 'two', voiceId: '', language: '' })
    const sayAgain = vi.fn()

    handleSentenceError({ code: 'sentence_queue_full' }, sayAgain)
    expect(sayAgain.mock.calls.map(([sentence]) => sentence.text)).toEqual(['two'])
    expect([wantsAudio(first), wantsAudio(second)]).toEqual([true, false])
    sentenceEnded(undefined)

    expect(sentencesAwaited()).toBe(false)
  })
})

describe('useVoiceOutput — a speak beside the sentence queue, and a socket that closes (#13766)', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceOutput().stopSpeaking()
    vi.clearAllMocks()
    audio.state = 'running'
    audio.decode = () => Promise.resolve({ duration: 1 })
  })

  it('keeps playing the queued sentences after a speak starts beside them', async () => {
    const { speakStreaming, sendVoiceFrame } = useVoiceOutput()
    await speakStreaming('queued A')
    await speakStreaming('queued B')
    await sendVoiceFrame({ type: 'speak', text: 'reply C' })
    const say = (type: string, text: string) => serverSend({ type, data: btoa('wav'), sentence_id: idOf(text) })

    say('tts_start', 'queued A')
    say('tts_start', 'reply C')
    say('tts_audio', 'queued A')
    say('tts_end', 'queued A')
    say('tts_start', 'queued B')
    say('tts_audio', 'queued B')

    await vi.waitFor(() => expect(audio.started).toHaveBeenCalledTimes(2))
  })

  it('says that speech was lost when the socket closes on unanswered sentences, unless it was stopped', async () => {
    await useVoiceOutput().speakStreaming('stopped')
    useVoiceOutput().stopSpeaking()
    FakeWebSocket.last?.onclose?.()
    expect(mockUnavailable).not.toHaveBeenCalled()

    await useVoiceOutput().speakStreaming('lost')
    FakeWebSocket.last?.onclose?.()

    expect(mockUnavailable).toHaveBeenCalledTimes(1)
    expect(saidOverHttp()).toEqual([])
  })
})

describe('useVoiceOutput — a sentence is said again in the voice it was asked in (#13299)', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceOutput().stopSpeaking()
    vi.clearAllMocks()
    audio.state = 'running'
    audio.decode = () => Promise.resolve({ duration: 1 })
  })

  afterEach(() => {
    Object.assign(chosen, { voice: 'v1', language: 'en' })
  })

  function changeTheChoice(): void {
    Object.assign(chosen, { voice: 'v2', language: 'de' })
  }

  it('keeps the voice and language of a queued sentence, and of one that waits behind it', async () => {
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('asked first')
    await speakStreaming('asked second')
    fails('asked first', false)
    await speakStreaming('falls back at once')
    changeTheChoice()

    spoken('asked second')

    await vi.waitFor(() => expect(askedOverHttpAs()).toEqual([['v1', 'en'], ['v1', 'en']]))
  })

  it('keeps the voice and language a frame named', async () => {
    await useVoiceOutput().sendVoiceFrame({ type: 'speak', text: 'named', voice_id: 'x', language: 'lv' })

    fails('named', false)

    await vi.waitFor(() => expect(askedOverHttpAs()).toEqual([['x', 'lv']]))
  })
})

describe('useVoiceOutput — a socket that was replaced reports late (#13766)', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceOutput().stopSpeaking()
    vi.clearAllMocks()
    audio.state = 'running'
    audio.decode = () => Promise.resolve({ duration: 1 })
  })

  it('says the loss once, at the replacement, and leaves the new socket and its sentences alone', async () => {
    const { speakStreaming, wsConnected } = useVoiceOutput()
    await speakStreaming('on the old one')
    const old = FakeWebSocket.last!
    old.readyState = 2 // closing, its close event not yet delivered

    await speakStreaming('on the new one')
    expect(FakeWebSocket.last).not.toBe(old)
    expect(mockUnavailable).toHaveBeenCalledTimes(1)
    const id = idOf('on the new one')
    old.onopen?.()
    old.onmessage?.({ data: JSON.stringify({ type: 'tts_end', sentence_id: id }) })
    old.onerror?.(new Event('error'))
    old.onclose?.()

    expect(wsConnected.value).toBe(true)
    expect(mockUnavailable).toHaveBeenCalledTimes(1)
    fails('on the new one', false)
    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['on the new one']))
  })

  it('goes over HTTP when the socket closes before it opened, without an error event', async () => {
    class ClosesFirst {
      static OPEN = 1
      onclose: (() => void) | null = null
      constructor() {
        setTimeout(() => this.onclose?.(), 0)
      }
      close() {}
    }
    FakeWebSocket.last?.onclose?.() // none is open from before
    vi.stubGlobal('WebSocket', ClosesFirst)

    await useVoiceOutput().speakStreaming('never on the socket')

    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['never on the socket']))
  })

  it('tries again after a socket that could not even be made', async () => {
    const { flushStreaming, wsConnected } = useVoiceOutput()
    class Refused {
      static OPEN = 1
      constructor() {
        throw new Error('refused')
      }
    }
    FakeWebSocket.last?.onclose?.() // none is open from before
    vi.stubGlobal('WebSocket', Refused)
    await flushStreaming()
    expect(wsConnected.value).toBe(false)

    vi.stubGlobal('WebSocket', FakeWebSocket)
    await flushStreaming()

    expect(wsConnected.value).toBe(true)
  })
})

describe('useVoiceOutput — audio that is lost on an open socket (#13299)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceOutput().stopSpeaking()
    FakeWebSocket.last?.onclose?.() // a new socket, whose idle timer runs on the fake clock
    vi.clearAllMocks()
    audio.state = 'running'
    audio.decode = () => Promise.resolve({ duration: 1 })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  async function ask(text: string): Promise<void> {
    const asked = useVoiceOutput().speakStreaming(text)
    await vi.advanceTimersByTimeAsync(1)
    await asked
  }

  it('does not drop an awaited sentence silently when the socket stays quiet', async () => {
    await ask('hung')

    await vi.advanceTimersByTimeAsync(60_000)
    expect(sentencesAwaited()).toBe(true)
    expect(mockUnavailable).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(31_000)
    expect(mockUnavailable).toHaveBeenCalledTimes(1)
    expect(sentencesAwaited()).toBe(false)
  })

  it("is still there for the server's error after the server's synthesis limit, and asks again", async () => {
    await ask('slow')
    await vi.advanceTimersByTimeAsync(61_000)

    fails('slow', false)

    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['slow']))
  })

  it('says nothing when a socket with nothing awaited is closed for being idle', async () => {
    await ask('answered')
    spoken('answered')

    await vi.advanceTimersByTimeAsync(120_000)

    expect(mockUnavailable).not.toHaveBeenCalled()
  })

  it('keeps what the next socket was asked when the one closed for being idle reports late', async () => {
    await ask('answered')
    spoken('answered')
    await vi.advanceTimersByTimeAsync(31_000)
    const idle = FakeWebSocket.last!
    await ask('next')

    idle.onclose?.()

    expect(FakeWebSocket.last).not.toBe(idle)
    expect(sentencesAwaited()).toBe(true)
    expect(mockUnavailable).not.toHaveBeenCalled()
  })

  it('says so when a chunk from the socket cannot be decoded, unless it was stopped', async () => {
    audio.decode = () => Promise.reject(new Error('bad chunk'))
    await ask('stopped')
    const chunk = (text: string) => serverSend({ type: 'tts_audio', data: btoa('wav'), sentence_id: idOf(text) })
    chunk('stopped')
    useVoiceOutput().stopSpeaking()
    await vi.advanceTimersByTimeAsync(1)
    expect(mockUnavailable).not.toHaveBeenCalled()

    await ask('garbled')
    chunk('garbled')

    await vi.waitFor(() => expect(mockUnavailable).toHaveBeenCalledTimes(1))
  })
})
