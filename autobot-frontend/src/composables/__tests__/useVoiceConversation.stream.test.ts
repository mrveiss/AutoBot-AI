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
}))
vi.mock('@/composables/bargeInMonitor', () => ({
  openBargeInMonitor: m.open,
  closeBargeInMonitor: m.close,
  listenPcm: (sink: ((frame: ArrayBuffer) => void) | null) => { m.sink = sink },
}))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    new: async () => {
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
const frame = () => m.sink!(new Int16Array(1600).buffer)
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

/** A conversation whose channel is ready. */
async function listening(mode: ConversationMode = 'hands-free') {
  const voice = useVoiceConversation()
  voice.micAccessAvailable.value = true
  voice.mode.value = mode
  await voice.activate()
  await settle()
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
  Object.assign(m, { sink: null, detectors: 0, spoken: [] })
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
  it('sends hands-free audio neither during a reply nor takes what began in its cooldown', async () => {
    const voice = await replying('hands-free')
    frame()
    frame()
    expect(ws().frames).toHaveLength(0)
    expect(ws().sent.filter((message) => message.type === 'reset')).toHaveLength(1)

    endReply()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    utter(2, 'the reply heard back')
    await settle()

    expect(sentTexts()).toEqual(['hello there'])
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
    expect(voice.state.value).toBe('listening')
    expect(recognisers).not.toHaveBeenCalled()
  })

  it.each([
    [4009, 'voice.speech_detection_unavailable'],
    [4029, 'voice.too_many_sessions'],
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
