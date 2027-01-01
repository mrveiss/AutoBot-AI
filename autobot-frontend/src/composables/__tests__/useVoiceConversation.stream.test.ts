// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Hands-free and full-duplex over the live audio channel (#22986). The conversation, the turn hold, the reply
// follower and the channel's client are real; the server's socket, the microphone, the detector, the upload, speech
// output and the chat are stood in for.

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
  speechEnd: null as ((audio: Float32Array) => void) | null,
  language: null as { value: string } | null,
}))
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
    new: async (options: { onSpeechEnd: (audio: Float32Array) => void }) => {
      await m.loading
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
      sendVoiceFrame: () => undefined,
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

const recognisers = vi.fn()
const ws = () => FakeAudioSocket.last()
const session = (key: string) => i18n.global.t(`chat.voice.session.${key}`)
const settle = () => vi.advanceTimersByTimeAsync(0)
/** A tenth of a second from the microphone, with a voice in it or without. */
const frame = (voiced = false) => m.sink!(new Int16Array(1600).fill(voiced ? 8000 : 0).buffer)
const voicedSent = () => ws().frames.filter((sent) => new Int16Array(sent)[0] !== 0).length
async function frames(count: number, voiced: boolean): Promise<void> {
  for (let i = 0; i < count; i++) {
    frame(voiced)
    await vi.advanceTimersByTimeAsync(100)
  }
}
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

const FIRST = 'The first sentence is long enough to be spoken alone.'

/** A turn heard and sent, with the first sentence of its reply being spoken. */
async function replying(mode: ConversationMode) {
  const voice = await listening(mode)
  utter(1, 'hello there')
  await settle()
  chat.sessions[0].messages.push({ id: 'a1', sender: 'assistant', content: `${FIRST} `, timestamp: new Date() })
  await vi.waitFor(() => expect(m.spoken).toEqual([FIRST]))
  expect(voice.state.value).toBe('speaking')
  return voice
}

beforeEach(() => {
  vi.useFakeTimers()
  useVoiceConversation().cleanup()
  _resetForTests()
  vi.clearAllMocks()
  Object.assign(m, { sink: null, lost: null, loading: null, speechEnd: null, detectors: 0, spoken: [] })
  if (m.language) m.language.value = 'en'
  m.token!.value = 't'
  m.open.mockImplementation(async (_frames: unknown, onVoice: (speaking: boolean) => void) => { m.onVoice = onVoice })
  m.upload.mockResolvedValue({ text: 'uploaded', notice: null })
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
})
afterEach(() => {
  useVoiceConversation().cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('what is heard over the channel', () => {
  it.each(['hands-free', 'full-duplex'] as const)('sends a final in %s, with no browser recogniser', async (mode) => {
    await listening(mode)
    frame()
    utter(1, 'what is the time')
    await settle()

    expect(ws().frames).toHaveLength(1)
    expect(sentTexts()).toEqual(['what is the time'])
    expect(recognisers).not.toHaveBeenCalled()
    expect(m.upload).not.toHaveBeenCalled()
    expect(m.detectors).toBe(0)
  })

  it('shows a partial and never sends it', async () => {
    const voice = await listening()
    begin(1)
    ws().say({ type: 'partial', utterance: 1, revision: 1, text: 'what is' })

    expect(voice.currentTranscript.value).toBe('what is')
    ws().say({ type: 'speech_cancel', utterance: 1 })
    await settle()
    expect(voice.currentTranscript.value).toBe('')
    expect(m.send).not.toHaveBeenCalled()
  })

  it('joins a sentence held across two utterances, the second ended before the first answer', async () => {
    await listening()
    begin(1)
    stop(1)
    begin(2)
    stop(2)

    final(1, 'Turn it up.', { pending: 1 }) // complete, and held for what is still coming
    await settle()
    expect(m.send).not.toHaveBeenCalled()
    final(2, 'Please.')
    await settle()

    expect(sentTexts()).toEqual(['Turn it up. Please.'])
  })

  it('takes an utterance the server refused for one with no words', async () => {
    const voice = await listening()
    begin(1)
    stop(1)
    ws().say({ type: 'error', code: 'voice.recognition_behind', utterance: 1, pending: 0 })
    await settle()

    expect(voice.errorMessage.value).toBe(session('recognitionBehind'))
    expect(voice.state.value).toBe('listening')
    utter(2, 'again')
    await settle()
    expect(sentTexts()).toEqual(['again'])
  })

  it('tells the server the language of a remembered turn', async () => {
    await listening()
    begin(1)
    stop(1)
    final(1, 'labdien', { turn_language: 'lv', turn_language_source: 'spoken' })
    await settle()

    expect(ws().sent).toContainEqual(expect.objectContaining({ type: 'config', previous_language: 'lv' }))
  })
})

describe('a reply and its echo', () => {
  it.each(['hands-free', 'full-duplex'] as const)('sends no %s audio while a reply is spoken', async (mode) => {
    await replying(mode)

    await frames(5, true)

    expect(ws().frames).toHaveLength(0)
    expect(ws().sent.filter((message) => message.type === 'reset')).toHaveLength(1)
  })

  it('sends the last moments first once a voice is heard over the reply', async () => {
    await replying('full-duplex')
    await frames(5, true)

    m.onVoice(true)
    frame(true)

    expect(ws().frames).toHaveLength(4)
  })

  it.each(['hands-free', 'full-duplex'] as const)('takes a %s answer that began in the echo cooldown', async (mode) => {
    const voice = await replying(mode)
    endReply()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))

    begin(2)
    await vi.advanceTimersByTimeAsync(2000)
    stop(2)
    final(2, 'yes please')
    await settle()

    expect(sentTexts()).toEqual(['hello there', 'yes please'])
  })

  it('keeps the start of an answer spoken into the cooldown, and sends it all', async () => {
    const voice = await replying('hands-free')
    await frames(3, false)
    endReply()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))

    await frames(4, true)
    expect(voicedSent()).toBe(0) // it may still be the reply's echo
    await frames(2, true)

    expect(voicedSent()).toBe(6)
    begin(2)
    await frames(8, true) // past the cooldown's end
    expect(voicedSent()).toBe(14) // none twice
    expect(ws().sent.filter((message) => message.type === 'reset')).toHaveLength(1) // the reply's own
  })

  it('sends nothing of an echo that ends where the echo of a reply would', async () => {
    const voice = await replying('hands-free')
    endReply()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))

    await frames(3, true)
    await frames(20, false)

    expect(voicedSent()).toBe(0)
  })

  it('holds back speech behind an unanswered one in a language without end words', async () => {
    m.language!.value = 'lv'
    await listening()
    begin(1)
    stop(1)

    await frames(3, true)
    expect(ws().frames).toHaveLength(0)
    final(1, '')
    await settle()
    frame(true)

    expect(voicedSent()).toBe(4)
  })

  it('ignores an utterance of a reply with no voice heard over it, and an echo of one with', async () => {
    await replying('full-duplex')

    utter(2, 'something else entirely')
    m.onVoice(true)
    utter(3, FIRST)
    await settle()

    expect(sentTexts()).toEqual(['hello there'])
  })

  it('takes words spoken over a reply', async () => {
    await replying('full-duplex')

    m.onVoice(true)
    utter(2, 'stop please')
    await settle()

    expect(sentTexts()).toEqual(['hello there', 'stop please'])
  })
})

describe('when the channel fails', () => {
  it('says the utterance was lost, retries, then records and uploads, saying so once', async () => {
    const voice = await listening()
    begin(1)

    ws().end(1011, 'voice.unavailable')
    expect(voice.errorMessage.value).toBe(session('utteranceLost'))
    for (const wait of [500, 1000, 2000]) {
      await vi.advanceTimersByTimeAsync(wait)
      ws().end(1006)
    }
    await vi.waitFor(() => expect(m.detectors).toBe(1))

    expect(FakeAudioSocket.made).toHaveLength(4)
    expect(m.fallbackNotice).toHaveBeenCalledTimes(1)
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    expect(recognisers).not.toHaveBeenCalled()
  })

  it.each([
    [4009, 'voice.speech_detection_unavailable'],
    [1008, 'voice.audio_too_fast'],
  ])('records and uploads at once after %i %s', async (code, reason) => {
    await listening()

    ws().end(code, reason)
    await vi.advanceTimersByTimeAsync(10000)

    await vi.waitFor(() => expect(m.detectors).toBe(1))
    expect(FakeAudioSocket.made).toHaveLength(1)
    expect(m.fallbackNotice).toHaveBeenCalledTimes(1)
  })

  it.each([
    [4009, 'speech.not_configured', 'speechRecognition.notConfigured'],
    [4001, '', 'chat.voice.session.accessRefused'],
    [4003, '', 'chat.voice.session.accessRefused'],
  ])('stops after %i %s, with nothing tried in its place', async (code, reason, key) => {
    const voice = await listening()

    ws().end(code, reason)
    await vi.advanceTimersByTimeAsync(10000)

    expect(voice.errorMessage.value).toBe(i18n.global.t(key))
    expect(voice.state.value).toBe('idle')
    expect(FakeAudioSocket.made).toHaveLength(1)
    expect(m.detectors).toBe(0)
    expect(m.upload).not.toHaveBeenCalled()
    expect(recognisers).not.toHaveBeenCalled()
  })

  it('takes the rest of speech the server cut as part of it', async () => {
    await listening()
    begin(1)
    ws().say({ type: 'speech_end', utterance: 1, cut: true })
    begin(2)
    stop(2)

    final(1, 'a very long')
    final(2, 'sentence')
    await settle()

    expect(sentTexts()).toEqual(['a very long sentence'])
  })

  it.each([
    [4001, 'voice.authentication_required'],
    [4003, 'voice.permission_required'],
  ])('stops when access is lost while connected (%i %s)', async (code, lost) => {
    const voice = await listening()
    begin(1)

    ws().say({ type: 'error', code: lost })
    ws().end(code, lost)
    await vi.advanceTimersByTimeAsync(10000)

    expect(voice.errorMessage.value).toBe(session('accessRefused'))
    expect(voice.state.value).toBe('idle')
    expect(FakeAudioSocket.made).toHaveLength(1)
    expect(m.close).toHaveBeenCalled()
    expect(m.detectors).toBe(0)
    expect(m.upload).not.toHaveBeenCalled()
  })

  it('records and uploads when there are too many sessions from the start', async () => {
    await opening()

    ws().end(4029, 'voice.too_many_sessions')

    await vi.waitFor(() => expect(m.detectors).toBe(1))
    expect(FakeAudioSocket.made).toHaveLength(1)
  })

  it('waits for its own dropped session to be given up before it gives the channel up', async () => {
    await listening()
    ws().end(1006)
    await vi.advanceTimersByTimeAsync(500)

    ws().end(4029, 'voice.too_many_sessions')
    await vi.advanceTimersByTimeAsync(10000)

    expect(FakeAudioSocket.made).toHaveLength(3)
    expect(m.fallbackNotice).not.toHaveBeenCalled()
  })

  it('says "connecting" until audio is taken, and again while it reconnects', async () => {
    const voice = await opening()
    frame(true)
    expect(voice.state.value).toBe('connecting')
    expect(voice.stateLabel.value).toBe(session('connecting'))
    expect(voice.audioLevel.value).toBe(0)

    ws().open()
    ws().say({ type: 'ready' })
    expect(voice.state.value).toBe('listening')
    ws().end(1006)
    expect(voice.state.value).toBe('connecting')

    await vi.advanceTimersByTimeAsync(500)
    ws().open()
    ws().say({ type: 'ready' })
    expect(voice.state.value).toBe('listening')
  })

  it('stops and says why when the microphone stops giving audio', async () => {
    const voice = await listening()

    m.lost!()

    expect(voice.errorMessage.value).toBe(session('micLost'))
    expect(voice.state.value).toBe('idle')
    expect(ws().closedWith).toBe(1000)
  })

  it('goes on listening after a reply during which the detector had to take over', async () => {
    let loaded: () => void = () => undefined
    m.loading = new Promise((resolve) => { loaded = resolve })
    const voice = await replying('hands-free')

    ws().end(1008, 'voice.audio_too_fast')
    endReply()
    await vi.waitFor(() => expect(voice.state.value).toBe('connecting'))
    loaded()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    await vi.advanceTimersByTimeAsync(2000)
    m.speechEnd!(new Float32Array(16))

    await vi.waitFor(() => expect(m.upload).toHaveBeenCalledTimes(1))
  })

  it('sends held words after their own wait when the connection goes', async () => {
    await listening()
    utter(1, 'set it to')
    begin(2)
    stop(2)

    ws().end(1006)
    await vi.advanceTimersByTimeAsync(4000)

    expect(sentTexts()).toEqual(['set it to'])
  })

  it('takes a slow connection notice down once words arrive again', async () => {
    const voice = await listening()
    ws().bufferedAmount = 200000
    frame(true)
    expect(voice.errorMessage.value).toBe(session('connectionSlow'))

    ws().bufferedAmount = 0
    utter(1, 'hello')

    expect(voice.errorMessage.value).toBe('')
  })

  it('holds a cut piece for its continuation in a language without end words', async () => {
    await listening()
    const lv = { turn_language: 'lv', turn_language_source: 'spoken' }
    begin(1)
    ws().say({ type: 'speech_end', utterance: 1, cut: true })
    begin(2)

    final(1, 'ļoti garš', lv)
    await vi.advanceTimersByTimeAsync(20000)
    expect(m.send).not.toHaveBeenCalled()
    stop(2)
    final(2, 'teikums', lv)
    await settle()

    expect(sentTexts()).toEqual(['ļoti garš teikums'])
  })

  it('opens another when the server ends the longest session', async () => {
    await listening()

    ws().end(1000, 'voice.session_ended')

    expect(FakeAudioSocket.made).toHaveLength(2)
    expect(m.fallbackNotice).not.toHaveBeenCalled()
  })

  it('says the microphone was refused', async () => {
    m.open.mockRejectedValue(Object.assign(new Error('no'), { name: 'NotAllowedError' }))
    const voice = useVoiceConversation()
    voice.micAccessAvailable.value = true
    voice.mode.value = 'hands-free'

    await voice.activate()

    expect(FakeAudioSocket.made).toHaveLength(0)
    expect(m.detectors).toBe(0)
    expect(voice.errorMessage.value).not.toBe('')
  })
})

describe('closing the channel', () => {
  it.each([
    ['mute', (voice: ReturnType<typeof useVoiceConversation>) => voice.stopListening()],
    ['a change of mode', (voice: ReturnType<typeof useVoiceConversation>) => voice.setMode('walkie-talkie')],
    ['closing the conversation', (voice: ReturnType<typeof useVoiceConversation>) => voice.cleanup()],
    ['signing out', () => { m.token!.value = null }],
  ])('stops the capture on %s, and ignores what the old socket still says', async (_name, act) => {
    const voice = await listening()
    const old = ws()
    old.say({ type: 'speech_start', utterance: 1 })
    old.say({ type: 'speech_end', utterance: 1 })

    act(voice)
    old.say({ type: 'final', utterance: 1, text: 'too late' })
    old.end(1006)
    await vi.advanceTimersByTimeAsync(10000)

    expect(old.closedWith).toBe(1000)
    expect(m.sink).toBeNull()
    expect(m.close).toHaveBeenCalled()
    expect(m.send).not.toHaveBeenCalled()
    expect(FakeAudioSocket.made).toHaveLength(1)
  })
})
