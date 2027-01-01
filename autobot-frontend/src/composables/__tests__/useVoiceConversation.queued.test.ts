// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** A transcription that gives back no text says why, and links to the saved recording (#23731). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const vad = vi.hoisted(() => ({ speechEnd: null as ((audio: Float32Array) => void) | null }))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    new: async (options: { onSpeechEnd: (audio: Float32Array) => void }) => {
      vad.speechEnd = options.onSpeechEnd
      return { start: () => undefined, destroy: () => undefined }
    },
  },
}))
const socket = vi.hoisted(() => ({ send: null as ((message: unknown) => void) | null }))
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
      speakStreaming: () => undefined,
      flushStreaming: () => undefined,
      subscribeVoiceMessages: (handler: (message: unknown) => void) => {
        socket.send = handler
        return () => undefined
      },
      sendVoiceFrame: () => undefined,
    }),
  }
})
vi.mock('@/composables/usePreferences', () => {
  const language = ref('en')
  return { usePreferences: () => ({ language }) }
})
vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({ effectiveVoiceId: ref('') }) }))
vi.mock('@/composables/useRealtimeVoice', () => {
  const connectionState = ref('idle')
  const errorMessage = ref('')
  return {
    useRealtimeVoice: () => ({
      connectionState,
      errorMessage,
      disconnectReason: ref(''),
      connect: () => undefined,
      disconnect: () => undefined,
    }),
  }
})
vi.mock('@/models/controllers', () => ({ useChatController: () => ({ sendMessage: async () => undefined }) }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ sessions: [], currentSessionId: null }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import { useVoiceConversation, _resetForTests } from '../useVoiceConversation'
import i18n from '@/i18n'
import en from '@/i18n/locales/en.json'
import de from '@/i18n/locales/de.json'
import apiClient from '@/utils/ApiClient'

// The app's i18n starts with no messages (#12342); initI18n() loads them before mount.
i18n.global.setLocaleMessage('en', en)

const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

async function speak(response: Response) {
  vi.mocked(apiClient.callRaw).mockResolvedValue(response)
  const voice = useVoiceConversation()
  voice.micAccessAvailable.value = true
  voice.mode.value = 'hands-free'
  voice.isActive.value = true
  voice.startListening()
  // The detector is loaded on demand, and a Response body is read over more than one tick.
  await vi.waitFor(() => expect(vad.speechEnd).not.toBeNull())
  vad.speechEnd!(new Float32Array(16))
  await vi.waitFor(() => expect(voice.transcriptionNotices.value).not.toHaveLength(0))
  return voice
}

describe('useVoiceConversation: answers without a transcript (#23731)', () => {
  beforeEach(() => {
    useVoiceConversation().cleanup()
    _resetForTests()
    vad.speechEnd = null
  })

  it.each([
    ['queued', 202, { recording_id: 41, status: 'queued' }],
    ['refused', 507, { detail: 'full' }],
    ['empty', 200, { text: '' }],
  ])('hears the next speech after a %s turn', async (_kind, status, body) => {
    vi.mocked(apiClient.callRaw).mockReset()
    vi.mocked(apiClient.callRaw).mockImplementation(async () => answer(status, body))
    const voice = useVoiceConversation()
    voice.micAccessAvailable.value = true
    voice.mode.value = 'hands-free'
    voice.isActive.value = true
    voice.startListening()
    await vi.waitFor(() => expect(vad.speechEnd).not.toBeNull())

    vad.speechEnd!(new Float32Array(16))
    expect(voice.state.value).toBe('processing')
    await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
    vad.speechEnd!(new Float32Array(16))
    await vi.waitFor(() => expect(apiClient.callRaw).toHaveBeenCalledTimes(2))
  })

  it('names the queued recording on 202', async () => {
    const voice = await speak(answer(202, { recording_id: 41, status: 'queued' }))
    expect(voice.transcriptionNotices.value).toEqual([{
      tone: 'info',
      messageKey: 'transcriber.queued.background',
      recordingId: 41,
    }])
    expect(voice.bubbles.value).toHaveLength(0)
  })

  it('names the saved recording when the queue is unavailable', async () => {
    const detail = { code: 'queue_unavailable', message: 'server text', recording_id: 42 }
    const voice = await speak(answer(503, { detail }))
    expect(voice.transcriptionNotices.value).toEqual([{
      tone: 'error',
      messageKey: 'transcriber.queued.queueUnavailable',
      recordingId: 42,
    }])
  })

  it.each([
    [507, 'transcriber.queued.noSpace'],
    [504, 'transcriber.queued.timedOut'],
    [422, 'transcriber.queued.unreadable'],
    [503, 'transcriber.queued.failed'],
  ])('gives a readable message for %i, never the server text', async (status, messageKey) => {
    const voice = await speak(answer(status, { detail: 'Traceback: boom' }))
    expect(voice.transcriptionNotices.value).toEqual([{ tone: 'error', messageKey, recordingId: null }])
    expect(voice.errorMessage.value).toBe('')
  })
})

describe('useVoiceConversation: what it says is in the chosen language (#22861)', () => {
  it('words the state label from the locale and follows a change of language', async () => {
    useVoiceConversation().cleanup()
    _resetForTests()
    const voice = useVoiceConversation()
    voice.mode.value = 'walkie-talkie'
    expect(voice.stateLabel.value).toBe(en.chat.voice.hintTapToSpeak)

    voice.mode.value = 'hands-free'
    expect(voice.stateLabel.value).toBe(en.chat.voice.session.ready)
    i18n.global.setLocaleMessage('de', de)
    i18n.global.locale.value = 'de'
    expect(voice.stateLabel.value).toBe(de.chat.voice.session.ready)
    i18n.global.locale.value = 'en'
  })
})

describe('useVoiceConversation: notices and server text (#22861)', () => {
  beforeEach(() => {
    useVoiceConversation().cleanup()
    _resetForTests()
    vad.speechEnd = null
  })

  it('keeps each recording link through later turns, and dismisses them one by one', async () => {
    const voice = await speak(answer(202, { recording_id: 41, status: 'queued' }))
    const ids = () => voice.transcriptionNotices.value.map((notice) => notice.recordingId)
    const turn = async (status: number, body: unknown, notices: number) => {
      vi.mocked(apiClient.callRaw).mockResolvedValue(answer(status, body))
      await vi.waitFor(() => expect(voice.state.value).toBe('listening'))
      vad.speechEnd!(new Float32Array(16))
      await vi.waitFor(() => expect(voice.transcriptionNotices.value).toHaveLength(notices))
    }
    await turn(507, { detail: 'full' }, 2)
    // The count is two already: wait for the ids, which change only once this answer has been read.
    await turn(202, { recording_id: 42, status: 'queued' }, 2)
    await vi.waitFor(() => expect(ids()).toEqual([41, 42]))

    voice.dismissNotice(voice.transcriptionNotices.value[0])
    expect(ids()).toEqual([42])
  })

  it('never shows the text of a socket error', async () => {
    const voice = useVoiceConversation()
    await voice.activate()
    socket.send!({ type: 'error', message: 'Traceback: boom' })

    expect(voice.errorMessage.value).toBe(en.chat.voice.session.serverError)
  })
})
