// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The wake word of hands-free mode (#20976). The conversation, the turn hold, the gate and the channel's client are
// real; the API, the server's socket, the microphone, the detector, the upload, speech output and the chat are stood
// in for.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { reactive, ref } from 'vue'

const m = vi.hoisted(() => ({
  onVoice: (() => undefined) as (speaking: boolean) => void,
  sink: null as ((frame: ArrayBuffer) => void) | null,
  open: vi.fn(),
  close: vi.fn(),
  detectors: 0,
  spoken: [] as string[],
  token: null as { value: string | null } | null,
  send: vi.fn(),
  upload: vi.fn(),
  fallbackNotice: vi.fn(),
  lost: null as (() => void) | null,
  loading: null as Promise<void> | null,
  speechStart: null as (() => void) | null,
  speechEnd: null as ((audio: Float32Array) => void) | null,
  language: null as { value: string } | null,
  call: vi.fn(),
  frames: vi.fn(),
}))
vi.mock('@/utils/ApiClient', () => ({ default: { call: m.call, get: vi.fn(), post: vi.fn(), put: vi.fn() } }))
vi.mock('@/composables/bargeInMonitor', () => ({
  openBargeInMonitor: m.open,
  closeBargeInMonitor: m.close,
  listenPcm: (sink: ((frame: ArrayBuffer) => void) | null, lost?: () => void) => {
    m.sink = sink
    m.lost = lost ?? null
  },
}))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    new: async (options: { onSpeechStart: () => void; onSpeechEnd: (audio: Float32Array) => void }) => {
      await m.loading
      m.speechStart = options.onSpeechStart
      m.speechEnd = options.onSpeechEnd
      m.detectors++
      return { start: () => undefined, destroy: () => undefined }
    },
  },
}))
vi.mock('@/utils/buildAuthenticatedWsUrl', async () => {
  const { ref: vueRef } = await import('vue')
  const token = vueRef<string | null>('t')
  m.token = token
  return { buildAuthenticatedWsSubprotocols: () => (token.value ? ['bearer', token.value] : null) }
})
vi.mock('@/composables/localSpeech', () => ({
  canRecord: () => true,
  isMicRefusal: (error: Error) => error.name === 'NotAllowedError',
  maxUtteranceMinutes: () => 5,
  recordUtterance: vi.fn(),
  transcribeSpeech: m.upload,
}))
vi.mock('@/composables/micCapture', () => ({ canOpenMic: () => true, openMicStream: vi.fn() }))
vi.mock('@/composables/useVoiceOutput', () => {
  const isSpeaking = ref(false)
  return {
    useVoiceOutput: () => ({
      isSpeaking,
      wsConnected: ref(false),
      unlockAudio: () => undefined,
      stopSpeaking: () => undefined,
      duckSpeech: () => undefined,
      speechToCome: () => false,
      speakStreaming: async (text: string) => { m.spoken.push(text) },
      flushStreaming: async () => undefined,
      subscribeVoiceMessages: () => () => undefined,
      sendVoiceFrame: m.frames,
    }),
  }
})
vi.mock('@/composables/voiceOutputNotices', () => ({
  notifyLiveAudioUnavailable: m.fallbackNotice,
  notifyHeldWordsDropped: vi.fn(),
  notifyReplyShortened: vi.fn(),
  notifySpeechUnavailable: vi.fn(),
  notifyVoiceNotOffered: vi.fn(),
}))
vi.mock('@/composables/voiceTextLimit', () => ({ speechTextLimit: async () => null }))
vi.mock('@/composables/usePreferences', () => {
  const language = ref('en')
  m.language = language
  return { usePreferences: () => ({ language }) }
})
vi.mock('@/composables/useRealtimeVoice', () => ({
  useRealtimeVoice: () => ({
    connectionState: ref('idle'), errorMessage: ref(''), disconnectReason: ref(''), connect: vi.fn(), disconnect: vi.fn(),
  }),
}))
vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({ effectiveVoiceId: ref('') }) }))
vi.mock('@/utils/cancelOwnTurn', () => ({ cancelOwnTurn: vi.fn() }))

const chat = reactive({
  currentSessionId: 'c1',
  sessions: [{ id: 'c1', messages: [] as { id: string; sender: string; content: string; timestamp: Date }[] }],
})
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => chat }))
vi.mock('@/models/controllers', () => ({ useChatController: () => ({ sendMessage: m.send }) }))

import i18n from '@/i18n'
import { _resetForTests, useVoiceConversation, type ConversationMode } from '../useVoiceConversation'
import { FakeAudioSocket } from './voiceAudioSocketFake'
import { WAKE_COMMAND_MS, WAKE_FOLLOWUP_MS, wakeView } from '../voiceWakeGate'
import { setWakeWordOnly, wakeWordFor, wakeWordOnly } from '../voiceWakePreference'

const recognisers = vi.fn()
const ws = () => FakeAudioSocket.last()
const session = (key: string) => i18n.global.t(`chat.voice.session.${key}`)
const settle = () => vi.advanceTimersByTimeAsync(0)
let endReply: () => void

const begin = (utterance: number) => ws().say({ type: 'speech_start', utterance })
const stop = (utterance: number) => ws().say({ type: 'speech_end', utterance, cut: false })
const final = (utterance: number, text: string, extra: Record<string, unknown> = {}) =>
  ws().say({ type: 'final', utterance, text, pending: 0, ...extra })
function utter(utterance: number, text: string): void {
  begin(utterance)
  stop(utterance)
  final(utterance, text)
}
const sentTexts = () => m.send.mock.calls.map((call) => call[0])

/** A conversation whose channel has been opened and has not answered. */
async function opening(mode: ConversationMode = 'hands-free') {
  const voice = useVoiceConversation()
  voice.micAccessAvailable.value = true
  voice.mode.value = mode
  await voice.activate()
  await settle()
  return voice
}

/** A conversation whose channel is ready. */
async function listening(mode: ConversationMode = 'hands-free') {
  const voice = await opening(mode)
  ws().open()
  ws().say({ type: 'ready' })
  return voice
}

/** What the server answers: the installation's words, and for a check what follows "hey autobot". */
let installed: string[] = []
const STATUS = '/api/voice/speech-setup/status'
const CHECK = '/api/wake_word/check'
function server(method: string, path: string, options?: { body: { text: string } }): Promise<unknown> {
  if (path === STATUS) return Promise.resolve({ configured: true, external: false, wake_words: installed })
  const said = options!.body.text
  const enabled = installed.length > 0
  const match = enabled ? /^hey autobot\b[\s,.!]*/i.exec(said) : null
  if (!match) return Promise.resolve({ detected: false, confidence: 0, enabled })
  return Promise.resolve({ detected: true, confidence: 1, enabled, command: said.slice(match[0].length) })
}
const checks = () => m.call.mock.calls.filter((call) => call[1] === CHECK).map((call) => call[2].body.text)
/** Past the echo cooldown that follows a reply. */
const quiet = () => vi.advanceTimersByTimeAsync(2000)

async function say(utterance: number, text: string): Promise<void> {
  utter(utterance, text)
  await settle()
}

/** The reply to what was just sent ends. */
async function replyEnds(): Promise<void> {
  endReply()
  await settle()
  await quiet()
}

/** Nothing of *text* was sent, shown, or passed on. */
function nowhere(voice: ReturnType<typeof useVoiceConversation>, text: string): void {
  expect(sentTexts()).toEqual([])
  expect(voice.bubbles.value).toEqual([])
  expect(voice.currentTranscript.value).toBe('')
  expect(JSON.stringify(m.frames.mock.calls)).not.toContain(text)
  expect(voice.errorMessage.value).not.toContain(text)
  expect(JSON.stringify(wakeView.value)).not.toContain(text)
}

beforeEach(() => {
  vi.useFakeTimers()
  useVoiceConversation().cleanup()
  _resetForTests()
  vi.clearAllMocks()
  localStorage.clear()
  installed = ['hey autobot']
  m.call.mockImplementation(server)
  Object.assign(m, { sink: null, lost: null, loading: null, speechEnd: null, detectors: 0, spoken: [] })
  if (m.language) m.language.value = 'en'
  m.token!.value = 't'
  m.open.mockResolvedValue(undefined)
  m.send.mockImplementation((_text: string, _options: unknown, sent: (id: string, message: unknown) => void) => {
    sent('c1', { onReplaced: () => undefined })
    return new Promise<void>((resolve) => { endReply = resolve })
  })
  chat.sessions[0].messages.length = 0
  FakeAudioSocket.made = []
  vi.stubGlobal('WebSocket', FakeAudioSocket)
  vi.stubGlobal('AudioWorkletNode', class {})
  vi.stubGlobal('SpeechRecognition', recognisers)
  vi.stubGlobal('webkitSpeechRecognition', recognisers)
  wakeWordFor('someone')
  setWakeWordOnly(true)
})
afterEach(() => {
  useVoiceConversation().cleanup()
  wakeWordFor(null)
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('the switch off', () => {
  it('is off until a person turns it on, and is each person\'s own', () => {
    localStorage.clear()
    wakeWordFor('first')
    expect(wakeWordOnly.value).toBe(false)
    setWakeWordOnly(true)
    wakeWordFor('second')
    expect(wakeWordOnly.value).toBe(false)
    wakeWordFor('first')
    expect(wakeWordOnly.value).toBe(true)
  })

  it('sends every utterance and asks the server nothing about wake words', async () => {
    setWakeWordOnly(false)
    await listening()

    await say(1, 'what is the time')

    expect(sentTexts()).toEqual(['what is the time'])
    expect(m.call.mock.calls.filter((call) => call[1] === CHECK || call[1] === STATUS)).toEqual([])
    expect(wakeView.value).toBeNull()
  })

  it('plays no part in full-duplex', async () => {
    await listening('full-duplex')

    await say(1, 'what is the time')

    expect(sentTexts()).toEqual(['what is the time'])
    expect(checks()).toEqual([])
  })
})

describe('waiting for the wake word', () => {
  it('names the words, and sends what follows one of them', async () => {
    const voice = await listening()
    expect(wakeView.value).toEqual({ kind: 'waiting', words: ['hey autobot'], ignored: false })
    expect(voice.stateLabel.value).toBe(session('waitingForWakeWord'))

    await say(1, 'Hey AutoBot, what is the time?')

    expect(sentTexts()).toEqual(['what is the time?'])
    expect(recognisers).not.toHaveBeenCalled()
  })

  it('drops the text of an utterance without it everywhere', async () => {
    const voice = await listening()

    begin(1)
    ws().say({ type: 'partial', utterance: 1, text: 'my private words' })
    expect(voice.currentTranscript.value).toBe('')
    stop(1)
    expect(voice.state.value).toBe('listening')
    final(1, 'my private words')
    await settle()

    nowhere(voice, 'private')
    expect(wakeView.value).toEqual({ kind: 'waiting', words: ['hey autobot'], ignored: true })
    expect(voice.state.value).toBe('listening')
  })

  it('takes the next utterance as the message after the wake word alone, for a limited time', async () => {
    await listening()

    await say(1, 'Hey AutoBot.')
    expect(sentTexts()).toEqual([])
    expect(wakeView.value).toEqual({ kind: 'open' })

    await say(2, 'what is the time')
    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('goes back to waiting when no message follows in time', async () => {
    const voice = await listening()
    await say(1, 'Hey AutoBot.')
    await vi.advanceTimersByTimeAsync(WAKE_COMMAND_MS)

    await say(2, 'what is the time')

    nowhere(voice, 'time')
  })

  it('does not lose the message said while the wake word alone is still being checked', async () => {
    await listening()
    let answer: (value: unknown) => void = () => undefined
    m.call.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))

    await say(1, 'Hey AutoBot.')
    await say(2, 'what is the time')
    expect(sentTexts()).toEqual([])
    answer({ detected: true, confidence: 1, enabled: true, command: '' })
    await settle()

    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('needs no wake word for the rest of a sentence it let through', async () => {
    await listening()

    await say(1, 'hey autobot turn on the lights and')
    expect(sentTexts()).toEqual([])
    await say(2, 'close the door')

    expect(sentTexts()).toEqual(['turn on the lights and close the door'])
    expect(checks()).toHaveLength(1)
  })
})

describe('around a reply', () => {
  it('takes an answer without the wake word for a limited time after it', async () => {
    await listening()
    await say(1, 'hey autobot hello')
    await replyEnds()

    await say(2, 'and tomorrow')

    expect(sentTexts()).toEqual(['hello', 'and tomorrow'])
  })

  it('needs the wake word again once that time is over', async () => {
    await listening()
    await say(1, 'hey autobot hello')
    await replyEnds()
    await vi.advanceTimersByTimeAsync(WAKE_FOLLOWUP_MS)

    await say(2, 'and tomorrow')

    expect(sentTexts()).toEqual(['hello'])
  })

  it('can be interrupted by a tap, and needs no wake word right after', async () => {
    const voice = await listening()
    await say(1, 'hey autobot hello')
    chat.sessions[0].messages.push({ id: 'a1', sender: 'assistant', content: 'A first sentence of the reply is here. ', timestamp: new Date() })
    await vi.waitFor(() => expect(voice.state.value).toBe('speaking'))
    await vi.advanceTimersByTimeAsync(WAKE_FOLLOWUP_MS)

    voice.toggleListening()
    await say(2, 'stop that and listen')

    expect(sentTexts()).toEqual(['hello', 'stop that and listen'])
  })
})

describe('when it cannot be used', () => {
  it('sends nothing when the check fails, says so, and goes on listening', async () => {
    const voice = await listening()
    m.call.mockImplementationOnce(() => Promise.reject(new Error('HTTP 503')))

    await say(1, 'hey autobot my private words')

    expect(voice.errorMessage.value).toBe(session('wakeCheckFailed'))
    nowhere(voice, 'private')
    expect(voice.state.value).toBe('listening')
    await say(2, 'hey autobot hello')
    expect(sentTexts()).toEqual(['hello'])
    expect(voice.errorMessage.value).toBe('')
  })

  it('says no wake word is set up while it is switched off for the installation', async () => {
    installed = []
    const voice = await listening()
    await settle()

    await say(1, 'hey autobot my private words')

    expect(wakeView.value).toEqual({ kind: 'notSetUp' })
    expect(checks()).toEqual([])
    nowhere(voice, 'private')
  })

  it('learns from a check that it was switched off meanwhile', async () => {
    await listening()
    await settle()
    installed = []

    await say(1, 'hey autobot hello')

    expect(wakeView.value).toEqual({ kind: 'notSetUp' })
    expect(sentTexts()).toEqual([])
  })
})

describe('a change while a check is running', () => {
  async function pending(): Promise<{ voice: ReturnType<typeof useVoiceConversation>; answer: () => Promise<void> }> {
    const voice = await listening()
    let resolve: (value: unknown) => void = () => undefined
    m.call.mockImplementationOnce(() => new Promise((done) => { resolve = done }))
    await say(1, 'hey autobot hello')
    return {
      voice,
      answer: async () => {
        resolve({ detected: true, confidence: 1, enabled: true, command: 'hello' })
        await settle()
      },
    }
  }

  it('sends nothing after the mode was changed', async () => {
    const { voice, answer } = await pending()
    voice.setMode('walkie-talkie')

    await answer()

    expect(sentTexts()).toEqual([])
    expect(voice.state.value).toBe('idle')
  })

  it('sends nothing after the switch was turned off, and then sends what is said', async () => {
    const { voice, answer } = await pending()
    setWakeWordOnly(false)

    await answer()
    expect(sentTexts()).toEqual([])
    expect(voice.state.value).toBe('listening')
    await say(2, 'what is the time')

    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('sends nothing after the conversation was closed', async () => {
    const { voice, answer } = await pending()
    voice.deactivate()

    await answer()

    expect(sentTexts()).toEqual([])
  })
})

describe('over the clip path', () => {
  async function clips(): Promise<ReturnType<typeof useVoiceConversation>> {
    vi.stubGlobal('AudioWorkletNode', undefined)
    const voice = await opening()
    await vi.waitFor(() => expect(m.speechEnd).not.toBeNull())
    return voice
  }

  async function clip(text: string): Promise<void> {
    m.upload.mockResolvedValueOnce({ text, notice: null })
    m.speechStart!()
    m.speechEnd!(new Float32Array(16))
    await settle()
  }

  it('sends what follows the wake word, and drops the rest', async () => {
    const voice = await clips()

    await clip('my private words')
    nowhere(voice, 'private')
    await clip('hey autobot hello')

    expect(sentTexts()).toEqual(['hello'])
  })
})
