// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// A reply is spoken while it streams (#22987), and only words, or a tap, interrupt it (#16805). The conversation
// and the reply follower are real; the microphone monitor, the detector, the recogniser, speech output and the
// chat are stood in for.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { reactive, ref } from 'vue'

type Detector = { onSpeechStart: () => void; onSpeechEnd: (audio: Float32Array) => void; onVADMisfire: () => void }

const m = vi.hoisted(() => ({
  detector: null as Detector | null,
  detectorsMade: 0,
  voice: (() => undefined) as (speaking: boolean) => void,
  spoken: [] as string[],
  heard: 'stop please',
  toCome: false,
  browser: false,
  stopSpeaking: vi.fn(),
  duck: vi.fn(),
  frames: vi.fn(),
  cancel: vi.fn(),
  send: vi.fn(),
  dropped: vi.fn(),
}))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    new: async (options: Detector) => {
      m.detector = options
      m.detectorsMade++
      return { start: () => undefined, destroy: () => undefined }
    },
  },
}))
vi.mock('@/composables/bargeInMonitor', () => ({
  openBargeInMonitor: async (_frames: unknown, onVoice: (speaking: boolean) => void) => { m.voice = onVoice },
  closeBargeInMonitor: () => undefined,
}))
vi.mock('@/composables/localSpeech', () => ({
  canRecord: () => true,
  isMicRefusal: () => false,
  maxUtteranceMinutes: () => 5,
  recordUtterance: vi.fn(),
  transcribeSpeech: async () => ({ text: await m.heard, notice: null }),
}))
vi.mock('@/composables/useVoiceOutput', () => {
  const isSpeaking = ref(false)
  return {
    useVoiceOutput: () => ({
      isSpeaking,
      wsConnected: ref(false),
      unlockAudio: () => undefined,
      stopSpeaking: m.stopSpeaking,
      duckSpeech: m.duck,
      speechToCome: () => m.toCome,
      speakStreaming: async (text: string) => { m.spoken.push(text) },
      flushStreaming: async () => undefined,
      subscribeVoiceMessages: () => () => undefined,
      sendVoiceFrame: m.frames,
    }),
  }
})
vi.mock('@/composables/browserSpeech', async () => {
  const { ref: vueRef } = await import('vue')
  return {
    browserRecogniser: () => (m.browser ? new FakeRecognition() : null),
    browserSpeechChosen: vueRef(false),
    browserSpeechOffline: () => undefined,
    browserLanguageTag: (lang: string) => lang,
    conversationMode: vueRef('walkie-talkie'),
  }
})
vi.mock('@/composables/micCapture', () => ({ canOpenMic: () => true, openMicStream: vi.fn() }))
vi.mock('@/composables/voiceOutputNotices', () => ({
  notifyHeldWordsDropped: m.dropped,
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
vi.mock('@/utils/cancelOwnTurn', () => ({ cancelOwnTurn: m.cancel }))

const chat = reactive({
  currentSessionId: 'c1',
  sessions: [{ id: 'c1', messages: [] as { id: string; sender: string; content: string; timestamp: Date }[] }],
})
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => chat }))
vi.mock('@/models/controllers', () => ({ useChatController: () => ({ sendMessage: m.send }) }))

class FakeRecognition {
  static made: FakeRecognition[] = []
  onstart: (() => void) | null = null
  onresult: ((event: unknown) => void) | null = null
  onend: (() => void) | null = null
  onerror: ((event: { error: string }) => void) | null = null
  continuous = false
  interimResults = false
  lang = ''
  constructor() { FakeRecognition.made.push(this) }
  start = () => this.onstart?.()
  stop = vi.fn(() => this.onend?.())
  abort = vi.fn()
}

import { _resetForTests, useVoiceConversation, type ConversationMode } from '../useVoiceConversation'
import { speechSettled } from '../voiceReplyEnd'
import { usePreferences } from '@/composables/usePreferences'

/** What the controller was given for the last send, and how the stream of its reply ends. */
let turn: { replace: () => void; end: () => void }
let replies = 0

function reply(content: string) {
  const message = { id: `a${++replies}`, sender: 'assistant', content, timestamp: new Date() }
  chat.sessions[0].messages.push(message)
  return chat.sessions[0].messages[chat.sessions[0].messages.length - 1]
}

const settle = () => new Promise((resolve) => setTimeout(resolve))
const FIRST = 'The first sentence is long enough to be spoken alone.'
const SECOND = 'The second sentence follows it a little later on.'

/** A turn that has been heard and sent, with the first sentence of its reply spoken. */
async function speakingReply(mode: ConversationMode = 'full-duplex') {
  const voice = useVoiceConversation()
  voice.micAccessAvailable.value = true
  voice.mode.value = mode
  await voice.activate()
  if (mode === 'hands-free') await vi.waitFor(() => expect(m.detector).not.toBeNull())
  else if (!m.browser) await vi.waitFor(() => expect(m.detector).not.toBeNull())
  if (m.browser) FakeRecognition.made[0].onresult!({ resultIndex: 0, results: [Object.assign([{ transcript: 'hello there' }], { isFinal: true })] })
  else m.detector!.onSpeechEnd(new Float32Array(16))
  await vi.waitFor(() => expect(m.send).toHaveBeenCalledTimes(1))
  const message = reply(`${FIRST} `)
  await vi.waitFor(() => expect(m.spoken).toEqual([FIRST]))
  expect(voice.state.value).toBe('speaking')
  return { voice, message }
}

describe('useVoiceConversation: speaking over a reply', () => {
  beforeEach(() => {
    useVoiceConversation().cleanup()
    _resetForTests()
    vi.clearAllMocks()
    Object.assign(m, { detector: null, detectorsMade: 0, spoken: [], heard: 'stop please', toCome: false, browser: false })
    FakeRecognition.made = []
    chat.sessions[0].messages.length = 0
    reply('An older answer that was there before.')
    m.send.mockImplementation((_text: string, _options: unknown, sent: (id: string, message: unknown) => void) => {
      let replace = () => undefined as void
      sent('c1', { onReplaced: (notify: () => void) => { replace = notify } })
      return new Promise<void>((resolve) => { turn = { replace: () => replace(), end: resolve } })
    })
  })

  it('speaks each sentence as it arrives, before the reply has ended, and nothing older', async () => {
    const { voice, message } = await speakingReply()

    message.content += SECOND
    turn.end()

    await vi.waitFor(() => expect(m.spoken).toEqual([FIRST, SECOND]))
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
  })

  it('ducks at a cough, and goes on with the rest of the reply', async () => {
    const { voice, message } = await speakingReply()

    m.voice(true)
    expect(m.duck).toHaveBeenLastCalledWith(true)
    m.detector!.onSpeechStart()
    m.detector!.onVADMisfire()

    expect(m.duck).toHaveBeenLastCalledWith(false)
    message.content += SECOND
    turn.end()
    await vi.waitFor(() => expect(m.spoken).toEqual([FIRST, SECOND]))
    expect(m.stopSpeaking).not.toHaveBeenCalled()
    expect(m.cancel).not.toHaveBeenCalled()
    expect(m.frames).not.toHaveBeenCalledWith({ type: 'barge_in' })
    expect(voice.state.value).not.toBe('processing')
  })

  it('goes on too when the sound is transcribed and holds no words', async () => {
    const { voice } = await speakingReply()
    m.heard = ''

    m.voice(true)
    m.detector!.onSpeechEnd(new Float32Array(16))
    await vi.waitFor(() => expect(m.duck).toHaveBeenLastCalledWith(false))

    expect(m.stopSpeaking).not.toHaveBeenCalled()
    expect(voice.state.value).toBe('speaking')
  })

  it('stops at words, drops the rest, and leaves the replacing to the message it sends', async () => {
    const { message } = await speakingReply()

    m.voice(true)
    m.detector!.onSpeechEnd(new Float32Array(16))
    await vi.waitFor(() => expect(m.send).toHaveBeenCalledTimes(2))

    expect(m.stopSpeaking).toHaveBeenCalled()
    expect(m.frames).toHaveBeenCalledWith({ type: 'barge_in' })
    expect(m.cancel).not.toHaveBeenCalled() // the new message replaces the turn: not twice
    message.content += SECOND
    await settle()
    expect(m.spoken).toEqual([FIRST])
  })

  it.each(['full-duplex', 'hands-free'] as const)('a tap interrupts at once and cancels the own turn (%s)', async (mode) => {
    const { voice, message } = await speakingReply(mode)

    voice.toggleListening()

    expect(m.stopSpeaking).toHaveBeenCalled()
    expect(m.cancel).toHaveBeenCalledWith('c1')
    expect(voice.state.value).toBe('listening')
    message.content += SECOND
    await settle()
    expect(m.spoken).toEqual([FIRST])
  })

  it('cancels no turn for a tap over a reply that has ended', async () => {
    const { voice } = await speakingReply()
    m.toCome = true // still playing
    turn.end()
    await settle()

    voice.toggleListening()

    expect(m.stopSpeaking).toHaveBeenCalled()
    expect(m.cancel).not.toHaveBeenCalled()
  })

  it('falls silent when a later message replaces the turn', async () => {
    const { voice, message } = await speakingReply()

    turn.replace()
    message.content += SECOND
    turn.end()
    await settle()

    expect(m.stopSpeaking).toHaveBeenCalled()
    expect(m.cancel).not.toHaveBeenCalled()
    expect(m.spoken).toEqual([FIRST])
    expect(voice.state.value).toBe('listening')
  })

  it('says nothing for a turn that added no reply, whatever the chat already holds', async () => {
    const voice = useVoiceConversation()
    voice.micAccessAvailable.value = true
    voice.mode.value = 'hands-free'
    await voice.activate()
    await vi.waitFor(() => expect(m.detector).not.toBeNull())
    m.detector!.onSpeechEnd(new Float32Array(16))
    await vi.waitFor(() => expect(m.send).toHaveBeenCalled())

    turn.end()

    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    expect(m.spoken).toEqual([])
  })

  it('opens no microphone again after a stop by hand', async () => {
    const { voice, message } = await speakingReply()

    voice.stopListening()
    message.content += SECOND // the reply goes on, and is spoken
    await vi.waitFor(() => expect(voice.state.value).toBe('speaking'))
    m.voice(true)
    turn.end()

    await vi.waitFor(() => expect(voice.state.value).toBe('idle'))
    await settle()
    expect(m.detectorsMade).toBe(1)
    expect(m.duck).not.toHaveBeenCalledWith(true)
  })

  it('a tap while the browser\'s recogniser is asking about a sound starts a fresh one', async () => {
    m.browser = true
    const { voice } = await speakingReply()
    m.voice(true)
    const asking = FakeRecognition.made[FakeRecognition.made.length - 1]

    voice.toggleListening()

    expect(asking.abort).toHaveBeenCalled()
    expect(voice.state.value).toBe('listening')
    expect(m.cancel).toHaveBeenCalledWith('c1')
  })

  it('asks the browser\'s recogniser what a sound was, and goes on when it heard no words', async () => {
    m.browser = true
    const { voice } = await speakingReply()
    const before = FakeRecognition.made.length

    m.voice(true)
    expect(FakeRecognition.made).toHaveLength(before + 1)
    expect(voice.state.value).toBe('speaking')
    m.voice(false)

    expect(FakeRecognition.made[before].stop).toHaveBeenCalled()
    expect(m.duck).toHaveBeenLastCalledWith(false)
    expect(m.stopSpeaking).not.toHaveBeenCalled()
  })
})

describe('useVoiceConversation: a sentence that stops in the middle (#13105)', () => {
  beforeEach(() => {
    useVoiceConversation().cleanup()
    _resetForTests()
    vi.clearAllMocks()
    Object.assign(m, { detector: null, detectorsMade: 0, spoken: [], heard: 'set it to', toCome: false, browser: false })
    chat.sessions[0].messages.length = 0
    m.send.mockImplementation(async () => undefined)
  })

  /** Hands-free listening, having heard the first half. */
  async function halfHeard() {
    const voice = useVoiceConversation()
    voice.micAccessAvailable.value = true
    voice.mode.value = 'hands-free'
    await voice.activate()
    await vi.waitFor(() => expect(m.detector).not.toBeNull())
    m.detector!.onSpeechEnd(new Float32Array(16))
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    expect(m.send).not.toHaveBeenCalled()
    return voice
  }

  it('is sent once, whole, when the rest arrives', async () => {
    await halfHeard()

    m.heard = '250'
    m.detector!.onSpeechStart()
    m.detector!.onSpeechEnd(new Float32Array(16))

    await vi.waitFor(() => expect(m.send).toHaveBeenCalledTimes(1))
    expect(m.send.mock.calls[0][0]).toBe('set it to 250')
  })

  it('is handed back to the person when the conversation is closed', async () => {
    const voice = await halfHeard()

    voice.deactivate()

    expect(m.dropped).toHaveBeenCalledWith('set it to')
    expect(m.send).not.toHaveBeenCalled()
  })

  it('is sent when the person stops listening', async () => {
    const voice = await halfHeard()

    voice.stopListening()

    expect(m.send.mock.calls[0][0]).toBe('set it to')
  })

  it('still interrupts the reply it was said over, and cancels the turn nothing has replaced yet', async () => {
    m.heard = 'hello'
    m.send.mockImplementation((_text: string, _options: unknown, sent: (id: string, message: unknown) => void) => {
      sent('c1', { onReplaced: () => undefined })
      return new Promise<void>(() => undefined)
    })
    await speakingReply()
    m.heard = 'set it to'

    m.voice(true)
    m.detector!.onSpeechEnd(new Float32Array(16))

    await vi.waitFor(() => expect(m.cancel).toHaveBeenCalledWith('c1'))
    expect(m.stopSpeaking).toHaveBeenCalled()
    expect(m.send).toHaveBeenCalledTimes(1)
  })
})

describe('useVoiceConversation: what is not an interruption, and what survives one', () => {
  beforeEach(() => {
    useVoiceConversation().cleanup()
    _resetForTests()
    vi.clearAllMocks()
    Object.assign(m, { detector: null, detectorsMade: 0, spoken: [], heard: 'stop please', toCome: false, browser: false })
    FakeRecognition.made = []
    chat.currentSessionId = 'c1'
    chat.sessions[0].messages.length = 0
    usePreferences().language.value = 'en'
    m.send.mockImplementation((_text: string, _options: unknown, sent: (id: string, message: unknown) => void) => {
      sent('c1', { onReplaced: () => undefined })
      return new Promise<void>((resolve) => { turn = { replace: () => undefined, end: resolve } })
    })
  })

  const say = () => m.detector!.onSpeechEnd(new Float32Array(16))

  it('drops a transcript of the reply\'s own words and goes on', async () => {
    await speakingReply()
    m.heard = FIRST

    m.voice(true)
    say()

    await vi.waitFor(() => expect(m.duck).toHaveBeenLastCalledWith(false))
    expect(m.send).toHaveBeenCalledTimes(1)
    expect(m.stopSpeaking).not.toHaveBeenCalled()
  })

  it('keeps the echo cooldown when the reply ends while a sound is over it', async () => {
    const { voice } = await speakingReply()
    m.voice(true)
    turn.end()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    m.detector!.onVADMisfire()

    say()
    await settle()

    expect(m.send).toHaveBeenCalledTimes(1)
  })

  it.each(['en', 'lv'])('keeps speech that ends while an earlier sound is transcribed (%s)', async (language) => {
    usePreferences().language.value = language
    await speakingReply()
    let first: (text: string) => void = () => undefined
    m.heard = new Promise<string>((resolve) => { first = resolve }) as unknown as string
    m.voice(true)
    say()
    m.detector!.onSpeechStart()
    say()
    m.heard = 'what about tomorrow'

    first('')

    await vi.waitFor(() => expect(m.send).toHaveBeenCalledTimes(2))
    expect(m.send.mock.calls[1][0]).toBe('what about tomorrow')
  })

  it('stays ducked while the person still talks when an earlier sound held no words', async () => {
    await speakingReply()
    m.heard = ''
    m.voice(true)
    say()
    m.detector!.onSpeechStart()
    await settle()
    expect(m.duck).toHaveBeenLastCalledWith(true)
    m.heard = 'what about tomorrow'

    say()

    await vi.waitFor(() => expect(m.send).toHaveBeenCalledTimes(2))
  })

  it('reads nothing that reaches the chat after the turn has ended', async () => {
    await speakingReply()
    m.toCome = true // the reply still plays
    turn.end()
    await settle()

    reply('The same answer again, brought by a history reload.')
    await settle()

    expect(m.spoken).toEqual([FIRST])
  })

  it('reads an error that takes the reply\'s place from its beginning', async () => {
    const { message } = await speakingReply()

    message.content = 'Response was interrupted due to an error.'
    turn.end()

    await vi.waitFor(() => expect(m.spoken).toEqual([FIRST, 'Response was interrupted due to an error.']))
  })

  it.each(['hello', 'set it to', null])('cancels nothing in the chat that was left (%s)', async (heard) => {
    const { voice } = await speakingReply()
    chat.currentSessionId = 'c2'

    if (heard === null) voice.toggleListening()
    else {
      m.heard = heard
      m.voice(true)
      say()
    }

    await vi.waitFor(() => expect(m.stopSpeaking).toHaveBeenCalled())
    expect(m.cancel).not.toHaveBeenCalled()
  })

  it.each(['network', 'not-allowed'])('goes on with the reply when the recogniser fails with %s', async (error) => {
    m.browser = true
    const { voice } = await speakingReply()
    m.voice(true)
    const made = FakeRecognition.made.length

    FakeRecognition.made[made - 1].onerror!({ error })

    expect(m.duck).toHaveBeenLastCalledWith(false)
    expect(voice.state.value).toBe('speaking')
    expect(FakeRecognition.made).toHaveLength(made)
  })

  it('listens again when a send fails before it has a chat, once earlier audio is over', async () => {
    m.send.mockRejectedValue(new Error('no chat'))
    m.toCome = true
    const voice = useVoiceConversation()
    voice.micAccessAvailable.value = true
    voice.mode.value = 'hands-free'
    await voice.activate()
    await vi.waitFor(() => expect(m.detector).not.toBeNull())
    say()
    await vi.waitFor(() => expect(m.send).toHaveBeenCalled())
    await settle()

    m.toCome = false
    speechSettled.value++

    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
  })
})
