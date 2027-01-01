// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Shared fakes for the tests of hands-free mode's wake word (#20976).
 *
 * Each test file names the mocked modules itself and takes the module body from here:
 * vi.mock('path', async () => (await import('./voiceWakeWordHarness')).xMock)
 * Nothing mocked may be imported here, nor anything that imports a mocked module: the
 * test file hands the real conversation to installWakeWordFakes().
 */

import { afterEach, beforeEach, expect, vi } from 'vitest'
import { reactive, ref } from 'vue'

import type { ConversationMode, useVoiceConversation } from '../useVoiceConversation'
import { FakeAudioSocket } from './voiceAudioSocketFake'

/** What the fakes record, and what a test can change about their answers. */
export const m = {
  sink: null as ((frame: ArrayBuffer) => void) | null,
  open: vi.fn(),
  close: vi.fn(),
  detectors: 0,
  spoken: [] as string[],
  token: ref<string | null>('t'),
  send: vi.fn(),
  upload: vi.fn(),
  fallbackNotice: vi.fn(),
  lost: null as (() => void) | null,
  loading: null as Promise<void> | null,
  speechStart: null as (() => void) | null,
  speechEnd: null as ((audio: Float32Array) => void) | null,
  language: ref('en'),
  call: vi.fn(),
  frames: vi.fn(),
  /** The installation's wake words, as the server answers them. */
  installed: [] as string[],
}

// ─── Dependency mocks ────────────────────────────────────

export const apiClientMock = { default: { call: m.call, get: vi.fn(), post: vi.fn(), put: vi.fn() } }

export const bargeInMock = {
  openBargeInMonitor: m.open,
  closeBargeInMonitor: m.close,
  listenPcm: (sink: ((frame: ArrayBuffer) => void) | null, lost?: () => void) => {
    m.sink = sink
    m.lost = lost ?? null
  },
}

export const vadMock = {
  MicVAD: {
    new: async (options: { onSpeechStart: () => void; onSpeechEnd: (audio: Float32Array) => void }) => {
      await m.loading
      m.speechStart = options.onSpeechStart
      m.speechEnd = options.onSpeechEnd
      m.detectors++
      return { start: () => undefined, destroy: () => undefined }
    },
  },
}

export const wsUrlMock = {
  buildAuthenticatedWsSubprotocols: () => (m.token.value ? ['bearer', m.token.value] : null),
}

export const localSpeechMock = {
  canRecord: () => true,
  isMicRefusal: (error: Error) => error.name === 'NotAllowedError',
  maxUtteranceMinutes: () => 5,
  recordUtterance: vi.fn(),
  transcribeSpeech: m.upload,
}

export const micCaptureMock = { canOpenMic: () => true, openMicStream: vi.fn() }

const isSpeaking = ref(false)
export const voiceOutputMock = {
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

export const voiceNoticesMock = {
  notifyLiveAudioUnavailable: m.fallbackNotice,
  notifyHeldWordsDropped: vi.fn(),
  notifyReplyShortened: vi.fn(),
  notifySpeechUnavailable: vi.fn(),
  notifyVoiceNotOffered: vi.fn(),
}

export const textLimitMock = { speechTextLimit: async () => null }

export const preferencesMock = { usePreferences: () => ({ language: m.language }) }

export const realtimeVoiceMock = {
  useRealtimeVoice: () => ({
    connectionState: ref('idle'), errorMessage: ref(''), disconnectReason: ref(''), connect: vi.fn(), disconnect: vi.fn(),
  }),
}

export const voiceProfilesMock = { useVoiceProfiles: () => ({ effectiveVoiceId: ref('') }) }

export const cancelTurnMock = { cancelOwnTurn: vi.fn() }

const chat = reactive({
  currentSessionId: 'c1',
  sessions: [{ id: 'c1', messages: [] as { id: string; sender: string; content: string; timestamp: Date }[] }],
})
export const chatStoreMock = { useChatStore: () => chat }
export const chatControllerMock = { useChatController: () => ({ sendMessage: m.send }) }
export const chatMessages = chat.sessions[0].messages

// ─── The server, the channel and the chat ────────────────

export const recognisers = vi.fn()
export const ws = () => FakeAudioSocket.last()
export const settle = () => vi.advanceTimersByTimeAsync(0)
export const sentTexts = () => m.send.mock.calls.map((call) => call[0])

let release: () => void
/** The chat's answer to what was last sent is complete. */
export const endReply = (): void => release()

export const begin = (utterance: number) => ws().say({ type: 'speech_start', utterance })
export const stop = (utterance: number) => ws().say({ type: 'speech_end', utterance, cut: false })
export const final = (utterance: number, text: string, extra: Record<string, unknown> = {}) =>
  ws().say({ type: 'final', utterance, text, pending: 0, ...extra })

export async function say(utterance: number, text: string): Promise<void> {
  begin(utterance)
  stop(utterance)
  final(utterance, text)
  await settle()
}

export const STATUS = '/api/voice/speech-setup/status'
/** What the server answers: the installation's words, and for a check what follows "hey autobot". */
function server(method: string, path: string, options?: { body?: { text: string } }): Promise<unknown> {
  if (path === STATUS) return Promise.resolve({ configured: true, external: false, wake_words: m.installed })
  const said = options!.body!.text
  const enabled = m.installed.length > 0
  const detected = enabled && /hey autobot/i.test(said)
  const match = enabled ? /(?:^|[.!?]\s+)hey autobot\b[\s,.!]*/i.exec(said) : null
  if (!match) return Promise.resolve({ detected, confidence: 0, enabled, addressed: false })
  const command = said.slice(match.index + match[0].length)
  const first_sentence = match.index === 0
  return Promise.resolve({ detected, confidence: 1, enabled, addressed: true, command, first_sentence })
}
/** The next check waits until it is answered: *command* is what follows the phrase it heard. */
export function holdCheck(command: string): () => Promise<void> {
  let resolve: (value: unknown) => void = () => undefined
  m.call.mockImplementationOnce(() => new Promise((done) => { resolve = done }))
  return async () => {
    resolve({ detected: true, confidence: 1, enabled: true, addressed: true, command, first_sentence: true })
    await settle()
  }
}

// ─── Setup ───────────────────────────────────────────────

/** The real modules under test, which only the test file may import. */
interface Conversation {
  useVoiceConversation: typeof useVoiceConversation
  _resetForTests: () => void
  wakeWordFor: (username: string | null) => void
  setWakeWordOnly: (on: boolean) => void
  wakeView: { value: unknown }
}

function resetFakes(): void {
  vi.clearAllMocks()
  localStorage.clear()
  m.installed = ['hey autobot']
  m.call.mockImplementation(server)
  m.upload.mockReset() // queued answers of one test must not reach the next
  Object.assign(m, { sink: null, lost: null, loading: null, speechEnd: null, detectors: 0, spoken: [] })
  m.language.value = 'en'
  m.token.value = 't'
  m.open.mockResolvedValue(undefined)
  m.send.mockImplementation((_text: string, _options: unknown, sent: (id: string, message: unknown) => void) => {
    sent('c1', { onReplaced: () => undefined })
    return new Promise<void>((resolve) => { release = resolve })
  })
  chatMessages.length = 0
  FakeAudioSocket.made = []
  vi.stubGlobal('WebSocket', FakeAudioSocket)
  vi.stubGlobal('AudioWorkletNode', class {})
  vi.stubGlobal('SpeechRecognition', recognisers)
  vi.stubGlobal('webkitSpeechRecognition', recognisers)
}

/** Register the setup of every test, and answer the helpers that need the real conversation. */
export function installWakeWordFakes(real: Conversation) {
  beforeEach(() => {
    vi.useFakeTimers()
    real.useVoiceConversation().cleanup()
    real._resetForTests()
    resetFakes()
    real.wakeWordFor('someone')
    real.setWakeWordOnly(true)
  })
  afterEach(() => {
    real.useVoiceConversation().cleanup()
    real.wakeWordFor(null)
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  /** A conversation whose channel has been opened and has not answered. */
  async function opening(mode: ConversationMode = 'hands-free') {
    const voice = real.useVoiceConversation()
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

  /** Nothing of *text* was sent, shown, or passed on. */
  function nowhere(voice: ReturnType<typeof useVoiceConversation>, text: string): void {
    expect(sentTexts()).toEqual([])
    expect(voice.bubbles.value).toEqual([])
    expect(voice.currentTranscript.value).toBe('')
    expect(JSON.stringify(m.frames.mock.calls)).not.toContain(text)
    expect(voice.errorMessage.value).not.toContain(text)
    expect(JSON.stringify(real.wakeView.value)).not.toContain(text)
  }

  return { opening, listening, nowhere }
}
