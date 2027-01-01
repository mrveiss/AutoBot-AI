// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24406: a reply that produces no audio returns the conversation to listening, and a full-duplex sentence that
// cannot be sent goes once over HTTP. The conversation and the speech output are real; the socket, the audio
// context, the speech routes and the detector are stood in for.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref, watch } from 'vue'

const vad = vi.hoisted(() => ({ speechEnd: null as ((audio: Float32Array) => void) | null }))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    new: async (options: { onSpeechEnd: (audio: Float32Array) => void }) => {
      vad.speechEnd = options.onSpeechEnd
      return { start: () => undefined, destroy: () => undefined }
    },
  },
}))
const chat = vi.hoisted(() => ({
  answer: null as (() => void) | null,
  messages: [] as Record<string, unknown>[],
}))
vi.mock('@/models/controllers', () => ({
  useChatController: () => ({
    // As the controller does it: the chat is named before the send, the reply is added while it runs.
    sendMessage: (_text: string, _options: unknown, sent: (id: string, message: unknown) => void) => {
      sent('c1', { onReplaced: () => undefined })
      return new Promise<void>((resolve) => {
        chat.answer = () => {
          chat.messages.push({ id: 'a1', sender: 'assistant', content: 'Hello there', timestamp: new Date() })
          resolve()
        }
      })
    },
  }),
}))
vi.mock('@/stores/useChatStore', () => ({
  useChatStore: () => ({ sessions: [{ id: 'c1', messages: chat.messages }], currentSessionId: 'c1' }),
}))
vi.mock('@/composables/voiceOutputNotices', () => ({
  NOTICE_COOLDOWN: 30_000,
  hasVoicesAvailable: vi.fn(),
  notifyNoVoices: vi.fn(),
  notifySpeechUnavailable: vi.fn(),
  notifySpeechNotPermitted: vi.fn(),
  notifyVoiceNotOffered: vi.fn(),
  notifyTapToEnableAudio: vi.fn(),
}))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({
    voices: ref([{ id: 'v1' }]),
    selectedVoiceId: ref(''),
    effectiveVoiceId: ref('v1'),
    selectVoice: vi.fn(),
    fetchPersonalityVoice: vi.fn(),
  }),
}))
vi.mock('@/composables/usePreferences', () => {
  const language = ref('en')
  return { usePreferences: () => ({ language }) }
})
vi.mock('@/composables/useRealtimeVoice', () => {
  const connectionState = ref('idle')
  const errorMessage = ref('')
  return {
    useRealtimeVoice: () => ({
      connectionState,
      errorMessage,
      disconnectReason: ref(''),
      connect: vi.fn(),
      disconnect: vi.fn(),
    }),
  }
})
const limit = vi.hoisted(() => ({ ask: async (): Promise<number | null> => null }))
vi.mock('@/composables/voiceTextLimit', () => ({
  speechTextLimit: () => limit.ask(),
  forgetSpeechTextLimit: () => undefined,
  textRefused: () => undefined,
}))
let token = 0
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', `t${token}`] }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import apiClient from '@/utils/ApiClient'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import {
  hasVoicesAvailable,
  notifySpeechNotPermitted,
  notifySpeechUnavailable,
} from '@/composables/voiceOutputNotices'
import { useVoiceConversation, _resetForTests } from '../useVoiceConversation'
import { useVoiceOutput } from '../useVoiceOutput'

type Frame = { type: string; text?: string; sentence_id?: string }

class FakeWebSocket {
  static OPEN = 1
  static made: FakeWebSocket[] = []
  static down = false
  readyState = 1
  onopen: (() => void) | null = null
  onerror: ((e: unknown) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  sent: Frame[] = []
  constructor() {
    FakeWebSocket.made.push(this)
    setTimeout(() => (FakeWebSocket.down ? this.onerror?.('down') : this.onopen?.()), 0)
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

const unavailable = { ok: false, status: 503 } as unknown as Response
const audio = {
  ok: true,
  headers: { get: () => null },
  blob: async () => ({ arrayBuffer: async () => new ArrayBuffer(4) }),
} as unknown as Response

const settle = () => new Promise((resolve) => setTimeout(resolve, 10))
const socket = () => FakeWebSocket.made[FakeWebSocket.made.length - 1]
const sentence = () => socket().sent.find((frame) => frame.type === 'speak_sentence')
const say = (type: string, extra: Record<string, unknown> = {}) =>
  socket().onmessage?.({ data: JSON.stringify({ type, sentence_id: sentence()?.sentence_id, ...extra }) })

/** A turn heard in hands-free mode, up to the moment the reply is ready; `listened` counts the returns. */
async function heardTurn() {
  const voice = useVoiceConversation()
  voice.micAccessAvailable.value = true
  voice.mode.value = 'hands-free'
  voice.isActive.value = true
  voice.startListening()
  await vi.waitFor(() => expect(vad.speechEnd).not.toBeNull())
  vad.speechEnd!(new Float32Array(16))
  await vi.waitFor(() => expect(chat.answer).not.toBeNull())
  await settle() // the transcript frame has opened the socket
  const listened = vi.fn()
  watch(voice.state, (now) => { if (now === 'listening') listened() }, { flush: 'sync' })
  return { voice, listened }
}

/** The reply is sent sentence by sentence over the socket, and nothing has answered yet. */
async function repliedTurn() {
  const turn = await heardTurn()
  chat.answer!()
  await vi.waitFor(() => expect(sentence()).toBeDefined())
  expect(turn.voice.state.value).toBe('speaking')
  return turn
}

/** A full-duplex reply whose first sentence finds the connection gone and no new one to be had. */
async function unsentSentence() {
  const turn = await heardTurn()
  turn.voice.mode.value = 'full-duplex'
  socket().readyState = 3
  FakeWebSocket.down = true
  chat.answer!()
  return turn
}

describe('useVoiceConversation: a reply without audio (#24406)', () => {
  beforeEach(async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubGlobal('AudioContext', FakeAudioContext)
    useVoiceConversation().cleanup()
    _resetForTests()
    useVoiceOutput().stopSpeaking()
    FakeWebSocket.made.forEach((made) => made.onclose?.({ code: 1000 }))
    await settle()
    FakeWebSocket.made = []
    FakeWebSocket.down = false
    token++
    started.length = 0
    vad.speechEnd = null
    chat.answer = null
    chat.messages.length = 0
    limit.ask = async () => null
    vi.clearAllMocks()
    vi.mocked(hasVoicesAvailable).mockResolvedValue(true)
    vi.mocked(fetchWithAuth).mockResolvedValue(unavailable)
    vi.mocked(apiClient.callRaw).mockImplementation(async () => new Response(JSON.stringify({ text: 'hello' })))
  })

  it('does not say a reply once another turn has begun while it was made ready (#24405)', async () => {
    let answer: (chars: number | null) => void = () => undefined
    const asked = vi.fn()
    limit.ask = () => new Promise((resolve) => { asked(); answer = resolve })
    const { voice } = await heardTurn()
    chat.answer!()
    await vi.waitFor(() => expect(asked).toHaveBeenCalled())
    limit.ask = async () => null

    voice.setMode('walkie-talkie') // gives the turn up, as a new recording does
    answer(null)
    await settle()

    expect(sentence()).toBeUndefined()
    expect(voice.state.value).toBe('idle')
  })

  it('listens again when the sentence fails on the connection and over HTTP', async () => {
    const { voice, listened } = await repliedTurn()

    say('error', { code: 'voice.speech_unavailable', audio_sent: false })
    say('tts_end')

    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    await settle()
    expect(fetchWithAuth).toHaveBeenCalledTimes(1)
    expect(listened).toHaveBeenCalledTimes(1)
  })

  it('listens again when the sentence is refused as too long, and does not ask for it again (#24405)', async () => {
    const { voice, listened } = await repliedTurn()

    say('error', { code: 'voice.text_too_long' })
    say('tts_end')

    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    await settle()
    expect(fetchWithAuth).not.toHaveBeenCalled()
    expect(listened).toHaveBeenCalledTimes(1)
  })

  it('waits for a retry that is still running', async () => {
    let answer: (response: Response) => void = () => undefined
    vi.mocked(fetchWithAuth).mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const { voice } = await repliedTurn()

    say('error', { code: 'voice.speech_unavailable', audio_sent: false })
    say('tts_end')
    await settle()
    expect(voice.state.value).toBe('speaking')

    answer(unavailable)
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
  })

  it('listens again when the connection is closed as not permitted', async () => {
    const { voice } = await repliedTurn()

    socket().onclose?.({ code: 4003 })

    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    expect(notifySpeechNotPermitted).toHaveBeenCalledTimes(1)
  })

  it('listens again when speech is switched off before any audio', async () => {
    const { voice } = await repliedTurn()
    const { voiceOutputEnabled, toggleVoiceOutput } = useVoiceOutput()
    voiceOutputEnabled.value = true

    toggleVoiceOutput()

    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
  })

  it('listens again when the reply is given up before it is sent', async () => {
    vi.mocked(hasVoicesAvailable).mockResolvedValue(false)
    const { voice, listened } = await heardTurn()

    chat.answer!()

    await vi.waitFor(() => expect(listened).toHaveBeenCalledTimes(1))
    expect(voice.state.value).toBe('listening')
    expect(sentence()).toBeUndefined()
  })

  it('listens again once after a reply that plays', async () => {
    const { voice, listened } = await repliedTurn()

    say('tts_start', { text: 'Hello there' })
    say('tts_audio', { data: btoa('wav') })
    say('tts_end')
    await vi.waitFor(() => expect(started).toHaveLength(1))
    await settle()
    expect(voice.state.value).toBe('speaking')

    started[0].onended?.()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    await settle()
    expect(listened).toHaveBeenCalledTimes(1)
  })

  it('ends a stopped reply at the stop, and not again during a newer turn', async () => {
    let offer: (available: boolean) => void = () => undefined
    vi.mocked(hasVoicesAvailable).mockReturnValue(new Promise((resolve) => { offer = resolve }))
    const { voice } = await heardTurn()
    chat.answer!()
    await vi.waitFor(() => expect(hasVoicesAvailable).toHaveBeenCalled())

    useVoiceOutput().stopSpeaking()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    voice.mode.value = 'full-duplex'
    voice.state.value = 'processing'
    offer(true)
    await settle()

    expect(voice.state.value).toBe('processing')
  })

  it('does not end a newer turn when an earlier reply is stopped during it', async () => {
    const { voice } = await repliedTurn()
    chat.answer = null
    voice.state.value = 'listening' // the person talks on
    vad.speechEnd!(new Float32Array(16))
    await vi.waitFor(() => expect(chat.answer).not.toBeNull())

    useVoiceOutput().stopSpeaking()
    await settle()

    expect(voice.state.value).toBe('processing')
  })

  it('says a full-duplex sentence that cannot be sent once over HTTP, and notices when that fails too', async () => {
    const { voice } = await unsentSentence()

    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    expect(fetchWithAuth).toHaveBeenCalledTimes(1)
    expect(notifySpeechUnavailable).toHaveBeenCalled()
  })

  it('plays the HTTP retry of an unsent full-duplex sentence and listens again after it', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValue(audio)
    const { voice, listened } = await unsentSentence()

    await vi.waitFor(() => expect(started).toHaveLength(1))
    await vi.waitFor(() => expect(voice.state.value).toBe('speaking'))

    started[0].onended?.()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    await settle()
    expect(listened).toHaveBeenCalledTimes(1)
    expect(notifySpeechUnavailable).not.toHaveBeenCalled()
  })
})
