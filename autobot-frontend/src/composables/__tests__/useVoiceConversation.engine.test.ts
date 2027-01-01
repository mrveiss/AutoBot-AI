// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** No voice mode starts the browser's recogniser unless the user has chosen it (#20094); here it is allowed. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

const m = vi.hoisted(() => ({
  sendMessage: vi.fn(),
  speechEnd: null as ((audio: Float32Array) => void) | null,
  destroy: vi.fn(),
  loading: null as Promise<void> | null,
  connectIfClosed: vi.fn(),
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
    connectIfClosed: m.connectIfClosed,
  }),
}))
vi.mock('@/models/controllers', () => ({ useChatController: () => ({ sendMessage: m.sendMessage }) }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ sessions: [], currentSessionId: null }) }))
vi.mock('@/utils/ApiClient', () => ({
  default: { callRaw: vi.fn(), call: vi.fn() },
}))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import apiClient from '@/utils/ApiClient'
import {
  browserRecogniser, browserSpeechAllowed, browserSpeechChosen, browserSpeechFor, setBrowserSpeechChosen,
} from '../browserSpeech'
import { _resetForTests, useVoiceConversation, type ConversationMode } from '../useVoiceConversation'
import { MAX_UTTERANCE_MS } from '../localSpeech'
import { FakeRecorder, installMicrophone, removeMicrophone } from './microphoneFake'

class FakeRecognition {
  static made: FakeRecognition[] = []
  static late = false // a real one reports its start and end only later
  continuous = false
  interimResults = false
  lang = ''
  onstart: (() => void) | null = null
  onresult: ((event: unknown) => void) | null = null
  onend: (() => void) | null = null
  onerror: ((event: { error: string }) => void) | null = null
  start = () => { if (!FakeRecognition.late) this.onstart?.() }
  stop = () => { if (!FakeRecognition.late) this.onend?.() }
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
  browserSpeechFor('ada')
  browserSpeechAllowed.value = true
  vi.mocked(apiClient.call).mockResolvedValue({ browser_recogniser_allowed: true } as never)
  FakeRecognition.made = []
  FakeRecognition.late = false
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

  it.each([
    [202, { status: 'queued', recording_id: 41 }, [41]],
    [507, { detail: 'full' }, []],
  ])('a given-up turn answered with %i leaves only the link to a kept recording', async (status, body, ids) => {
    let answer: (response: Response) => void = () => undefined
    vi.mocked(apiClient.callRaw).mockImplementation(() => new Promise((resolve) => { answer = resolve }))
    const voice = converse('walkie-talkie')
    voice.startListening()
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    voice.stopListening()
    voice.deactivate()
    answer(new Response(JSON.stringify(body), { status }))
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(voice.transcriptionNotices.value.map((notice) => notice.recordingId)).toEqual(ids)
  })

  it('ends a forgotten recording at the limit, sends it and says so', async () => {
    vi.useFakeTimers()
    try {
      const voice = converse('walkie-talkie')
      voice.startListening()
      await vi.advanceTimersByTimeAsync(MAX_UTTERANCE_MS - 1)
      expect(FakeRecorder.last?.state).toBe('recording')
      await vi.advanceTimersByTimeAsync(1)
      expect(FakeRecorder.last?.state).toBe('inactive')
      expect(voice.errorMessage.value).not.toBe('')
    } finally {
      vi.useRealTimers()
    }
    await vi.waitFor(() => expect(m.sendMessage).toHaveBeenCalledWith('sveiki', expect.anything()))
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

  it('two presses before the recogniser has started make one, which a withdrawal stops', async () => {
    FakeRecognition.late = true
    setBrowserSpeechChosen(true)
    const voice = converse('walkie-talkie')
    voice.startListening()
    voice.startListening()
    expect(FakeRecognition.made).toHaveLength(1)
    setBrowserSpeechChosen(false)
    await vi.waitFor(() => expect(FakeRecognition.made[0].abort).toHaveBeenCalled())
  })

  it('a start reported after the conversation was closed changes nothing', () => {
    FakeRecognition.late = true
    setBrowserSpeechChosen(true)
    const voice = converse('walkie-talkie')
    voice.startListening()
    voice.deactivate()
    FakeRecognition.made[0].onstart?.()
    expect(voice.state.value).toBe('idle')
  })

  it('does not open the microphone again when the network is missed only after Stop', () => {
    FakeRecognition.late = true
    setBrowserSpeechChosen(true)
    const voice = converse('walkie-talkie')
    voice.startListening()
    FakeRecognition.made[0].onstart!()
    voice.stopListening()
    FakeRecognition.made[0].onerror!({ error: 'network' })
    FakeRecognition.made[0].onend!()
    expect(FakeRecorder.last).toBeNull()
    expect(voice.state.value).toBe('idle')
    expect(voice.errorMessage.value).not.toBe('')
  })

  it('realtime starts no recogniser and no recording of its own', () => {
    setBrowserSpeechChosen(true)
    const voice = converse('realtime-webrtc')
    voice.errorMessage.value = 'the voice provider changed'
    voice.toggleListening()
    expect(FakeRecognition.made).toHaveLength(0)
    expect(FakeRecorder.last).toBeNull()
    expect(voice.state.value).toBe('idle')
    // #9025: the button asks for the call again, and the old message is cleared before it starts
    expect(m.connectIfClosed).toHaveBeenCalledOnce()
    ;(m.connectIfClosed.mock.calls[0][0] as () => void)()
    expect(voice.errorMessage.value).toBe('')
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
      const reloaded = await import('../browserSpeech')
      reloaded.browserSpeechFor('ada')
      return reloaded.browserSpeechChosen.value
    }
    localStorage.clear()
    expect(await stored()).toBe(false)
    setBrowserSpeechChosen(true)
    expect(await stored()).toBe(true)
    setBrowserSpeechChosen(false)
    expect(await stored()).toBe(false)
  })
})

describe('on a shared computer', () => {
  it('the next person has not chosen anything, and the first finds their own choice again', () => {
    setBrowserSpeechChosen(true)
    browserSpeechFor(null) // signed out
    expect(browserRecogniser()).toBeNull()
    browserSpeechFor('grace')
    expect(browserRecogniser()).toBeNull()
    browserSpeechFor('ada')
    browserSpeechAllowed.value = true // asked again after a sign-in
    expect(browserRecogniser()).not.toBeNull()
  })

  it('a sign-out stops a recogniser that is listening', async () => {
    setBrowserSpeechChosen(true)
    converse('walkie-talkie').startListening()
    browserSpeechFor(null)
    await vi.waitFor(() => expect(FakeRecognition.made[0].abort).toHaveBeenCalled())
  })
})

describe('a choice that cannot be stored', () => {
  it('is still withdrawn for the next page load', () => {
    setBrowserSpeechChosen(true)
    const full = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
    setBrowserSpeechChosen(false)
    full.mockRestore()
    browserSpeechFor('ada') // the next page load
    expect(browserSpeechChosen.value).toBe(false)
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
