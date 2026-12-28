// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** No voice mode starts the browser's recogniser unless the user has chosen it (#20094). */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

const m = vi.hoisted(() => ({
  sendMessage: vi.fn(),
  speechEnd: null as ((audio: Float32Array) => void) | null,
  destroy: vi.fn(),
  loading: null as Promise<void> | null,
}))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    new: async (options: { onSpeechEnd: (audio: Float32Array) => void }) => {
      await m.loading
      m.speechEnd = options.onSpeechEnd
      return { start: () => undefined, destroy: m.destroy }
    },
  },
}))
vi.mock('@/composables/useVoiceOutput', () => {
  const isSpeaking = ref(false)
  return {
    useVoiceOutput: () => ({
      isSpeaking,
      wsConnected: ref(false),
      unlockAudio: () => undefined,
      stopSpeaking: () => undefined,
      speakStreaming: () => undefined,
      flushStreaming: () => undefined,
      subscribeVoiceMessages: () => () => undefined,
      sendVoiceFrame: () => undefined,
    }),
  }
})
vi.mock('@/composables/usePreferences', () => {
  const language = ref('lv')
  return { usePreferences: () => ({ language }) }
})
vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({ effectiveVoiceId: ref('') }) }))
vi.mock('@/composables/useRealtimeVoice', () => ({
  useRealtimeVoice: () => ({
    connectionState: ref('idle'), errorMessage: ref(''), disconnectReason: ref(''), connect: vi.fn(), disconnect: vi.fn(),
  }),
}))
vi.mock('@/models/controllers', () => ({ useChatController: () => ({ sendMessage: m.sendMessage }) }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ sessions: [], currentSessionId: null }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import apiClient from '@/utils/ApiClient'
import { browserRecogniser, browserSpeechChosen, setBrowserSpeechChosen } from '../browserSpeech'
import { _resetForTests, useVoiceConversation, type ConversationMode } from '../useVoiceConversation'
import { FakeRecorder, installMicrophone, removeMicrophone } from './microphoneFake'

class FakeRecognition {
  static made: FakeRecognition[] = []
  continuous = false
  interimResults = false
  lang = ''
  onstart: (() => void) | null = null
  onresult: ((event: unknown) => void) | null = null
  onend: (() => void) | null = null
  onerror: ((event: { error: string }) => void) | null = null
  start = () => this.onstart?.()
  stop = () => this.onend?.()
  abort = vi.fn()
  constructor() { FakeRecognition.made.push(this) }
}

const win = window as unknown as Record<string, unknown>
const heard = (text: string) => new Response(JSON.stringify({ text }), { status: 200 })

/** An open conversation in *mode*, before anything listens. */
function converse(mode: ConversationMode) {
  const voice = useVoiceConversation()
  voice.micAccessAvailable.value = true
  voice.mode.value = mode
  voice.isActive.value = true
  return voice
}

beforeEach(() => {
  useVoiceConversation().cleanup()
  _resetForTests()
  setBrowserSpeechChosen(false) // also forgets an earlier 'no network'
  FakeRecognition.made = []
  win.SpeechRecognition = FakeRecognition
  win.webkitSpeechRecognition = FakeRecognition
  m.speechEnd = null
  m.loading = null
  m.destroy.mockReset()
  m.sendMessage.mockReset().mockResolvedValue(undefined)
  vi.mocked(apiClient.callRaw).mockReset().mockImplementation(async () => heard('sveiki'))
  installMicrophone()
})
afterEach(() => {
  localStorage.clear()
  useVoiceConversation().cleanup()
  browserSpeechChosen.value = false
  delete win.SpeechRecognition
  delete win.webkitSpeechRecognition
  removeMicrophone()
})

describe('without the user\'s choice', () => {
  it('walkie-talkie records and sends what AutoBot heard', async () => {
    const voice = converse('walkie-talkie')
    voice.startListening()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    voice.stopListening()
    await vi.waitFor(() => expect(m.sendMessage).toHaveBeenCalledWith('sveiki', expect.anything()))
    expect(FakeRecognition.made).toHaveLength(0)
  })

  it('full-duplex finds and sends each utterance without a tap', async () => {
    const voice = converse('full-duplex')
    voice.startListening()
    await vi.waitFor(() => expect(m.speechEnd).not.toBeNull())
    m.speechEnd!(new Float32Array(16))
    await vi.waitFor(() => expect(m.sendMessage).toHaveBeenCalledWith('sveiki', expect.anything()))
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    expect(FakeRecognition.made).toHaveLength(0)
  })

  it('hands-free does not use it either', async () => {
    converse('hands-free').startListening()
    await vi.waitFor(() => expect(m.speechEnd).not.toBeNull())
    expect(FakeRecognition.made).toHaveLength(0)
  })

  it('a second tap while the browser asks for the microphone opens it only once', async () => {
    const open = vi.spyOn(navigator.mediaDevices, 'getUserMedia')
    const voice = converse('walkie-talkie')
    voice.startListening()
    voice.startListening()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    expect(open).toHaveBeenCalledTimes(1)
  })

  it('a late answer does not disturb the mode chosen after it was asked for', async () => {
    let answer: (response: Response) => void = () => undefined
    vi.mocked(apiClient.callRaw).mockImplementation(() => new Promise((resolve) => { answer = resolve }))
    const voice = converse('walkie-talkie')
    voice.startListening()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    voice.stopListening()
    voice.setMode('hands-free')
    await vi.waitFor(() => expect(m.speechEnd).not.toBeNull())
    answer(heard('late'))
    await new Promise((resolve) => setTimeout(resolve))
    expect(m.sendMessage).not.toHaveBeenCalled()
    expect(voice.state.value).toBe('listening')
  })

  it('closes a full-duplex microphone that opened after the conversation was closed', async () => {
    const track = installMicrophone()
    const voice = useVoiceConversation()
    voice.micAccessAvailable.value = true
    voice.mode.value = 'full-duplex'
    const opening = voice.activate()
    voice.deactivate()
    await opening
    expect(track.stop).toHaveBeenCalled()
    expect(m.speechEnd).toBeNull()
  })

  it('closes a detector that finished loading after the conversation was closed', async () => {
    let loaded: () => void = () => undefined
    m.loading = new Promise((resolve) => { loaded = resolve })
    const voice = converse('full-duplex')
    voice.startListening()
    voice.deactivate()
    loaded()
    await vi.waitFor(() => expect(m.destroy).toHaveBeenCalled())
    expect(voice.state.value).toBe('idle')
  })
})

describe('with the user\'s choice', () => {
  it.each(['walkie-talkie', 'full-duplex'] as const)('%s uses the browser\'s recogniser', (mode) => {
    setBrowserSpeechChosen(true)
    const voice = converse(mode)
    voice.startListening()
    expect(FakeRecognition.made).toHaveLength(1)
    expect(FakeRecognition.made[0].lang).toBe('lv-LV')
    expect(voice.state.value).toBe('listening')
  })

  it('full-duplex goes on when the browser ends by itself, and stays stopped after a tap', async () => {
    setBrowserSpeechChosen(true)
    const voice = converse('full-duplex')
    voice.startListening()
    FakeRecognition.made[0].onend!()
    await vi.waitFor(() => expect(FakeRecognition.made).toHaveLength(2))
    expect(voice.state.value).toBe('listening')

    voice.stopListening()
    await new Promise((resolve) => setTimeout(resolve, 150)) // longer than the restart takes
    expect(voice.state.value).toBe('idle')
    expect(FakeRecognition.made).toHaveLength(2)
  })

  it('realtime starts no recogniser and no recording of its own', () => {
    setBrowserSpeechChosen(true)
    const voice = converse('realtime-webrtc')
    voice.toggleListening()
    expect(FakeRecognition.made).toHaveLength(0)
    expect(FakeRecorder.last).toBeNull()
    expect(voice.state.value).toBe('idle')
  })

  it('goes over to AutoBot\'s own when the browser\'s has no network', async () => {
    setBrowserSpeechChosen(true)
    const voice = converse('walkie-talkie')
    voice.startListening()
    FakeRecognition.made[0].onerror!({ error: 'network' })
    await vi.waitFor(() => expect(FakeRecorder.last?.state).toBe('recording'))
    expect(voice.state.value).toBe('listening')
    expect(FakeRecognition.made).toHaveLength(1)
  })

  it('stops the browser\'s recogniser at once when the choice is withdrawn', async () => {
    setBrowserSpeechChosen(true)
    converse('full-duplex').startListening()
    setBrowserSpeechChosen(false)
    await vi.waitFor(() => expect(FakeRecognition.made[0].abort).toHaveBeenCalled())
    await vi.waitFor(() => expect(m.speechEnd).not.toBeNull())
    expect(FakeRecognition.made).toHaveLength(1)
  })
})

describe('browserRecogniser', () => {
  it('is handed out only after the choice, and only when the browser has one', () => {
    expect(browserRecogniser()).toBeNull()
    browserSpeechChosen.value = true
    expect(browserRecogniser()).toBeInstanceOf(FakeRecognition)
    delete win.SpeechRecognition
    delete win.webkitSpeechRecognition
    expect(browserRecogniser()).toBeNull()
  })

  it('keeps the choice across a reload, and takes only a recorded choice for one', async () => {
    const stored = async () => {
      vi.resetModules()
      return (await import('../browserSpeech')).browserSpeechChosen.value
    }
    localStorage.clear()
    expect(await stored()).toBe(false)
    setBrowserSpeechChosen(true)
    expect(await stored()).toBe(true)
    setBrowserSpeechChosen(false)
    expect(await stored()).toBe(false)
  })
})

describe('no source file bypasses the choice', () => {
  const sources = import.meta.glob(
    ['../../**/*.{ts,vue,js}', '!../../**/__tests__/**', '!../../**/*.{test,spec}.*', '!../../**/*.stories.*'],
    { query: '?raw', import: 'default', eager: true },
  ) as Record<string, string>
  // The member itself in any spelling; `SpeechRecognitionResult` and other type names are not it.
  const RECOGNISER = /\b(?:webkit)?SpeechRecognition\b/

  it('the browser\'s recogniser is named only in browserSpeech.ts', () => {
    expect(Object.keys(sources).length).toBeGreaterThan(100) // the glob reached the source tree
    const users = Object.entries(sources).filter(([, text]) => RECOGNISER.test(text)).map(([path]) => path)
    expect(users).toEqual(['../browserSpeech.ts'])
  })
})
