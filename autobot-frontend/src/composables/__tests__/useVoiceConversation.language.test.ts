// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #20113: one language for a voice turn's message, its reply's speech and the next turn's recognition. The
// server's answer is stood in for, so this shows that the value is carried, not that a language is heard.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { reactive } from 'vue'

const m = vi.hoisted(() => ({
  finished: null as ((audio: Blob) => void) | null,
  language: 'lv',
  asked: [] as unknown[][],
  sent: [] as Record<string, unknown>[],
  spoken: [] as unknown[][],
}))
const chat = vi.hoisted(() => ({ store: null as unknown as { sessions: { messages: Record<string, unknown>[] }[] } }))

vi.mock('@/composables/localSpeech', () => ({
  canRecord: () => true,
  isMicRefusal: () => false,
  maxUtteranceMinutes: () => 5,
  recordUtterance: (events: { started: () => void; finished: (audio: Blob) => void }) => {
    m.finished = events.finished
    events.started()
    return { finish: () => undefined, cancel: () => undefined }
  },
  transcribeSpeech: async (...args: unknown[]) => {
    m.asked.push(args)
    return { text: 'sveiki', notice: null, language: { code: m.language, source: 'spoken', heard: m.language } }
  },
}))
vi.mock('@/composables/useVoiceOutput', async () => {
  const { ref: vueRef } = await import('vue')
  const isSpeaking = vueRef(false)
  return {
    useVoiceOutput: () => ({
      isSpeaking,
      wsConnected: vueRef(false),
      unlockAudio: () => undefined,
      stopSpeaking: () => undefined,
      duckSpeech: () => undefined,
      speechToCome: () => false,
      speakStreaming: async (...args: unknown[]) => { m.spoken.push(args) },
      flushStreaming: async () => undefined,
      subscribeVoiceMessages: () => () => undefined,
      sendVoiceFrame: async () => undefined,
    }),
  }
})
vi.mock('@/models/controllers', () => ({
  useChatController: () => ({
    sendMessage: async (_text: string, options: Record<string, unknown>, sent: (id: string, message: unknown) => void) => {
      m.sent.push(options)
      sent('c1', { onReplaced: () => undefined })
      chat.store.sessions[0].messages.push({ id: `a${m.sent.length}`, sender: 'assistant', content: 'Labdien.', timestamp: new Date() })
    },
  }),
}))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => chat.store }))
vi.mock('@/composables/browserSpeech', async () => {
  const { ref: vueRef } = await import('vue')
  return {
    browserRecogniser: () => null,
    browserSpeechChosen: vueRef(false),
    browserSpeechOffline: () => undefined,
    browserLanguageTag: (lang: string) => lang,
    conversationMode: vueRef('walkie-talkie'),
  }
})
vi.mock('@/composables/micCapture', () => ({ canOpenMic: () => true, openMicStream: vi.fn() }))
vi.mock('@/composables/voiceOutputNotices', () => ({
  notifyHeldWordsDropped: () => undefined,
  notifyReplyShortened: () => undefined,
}))
vi.mock('@/composables/usePreferences', async () => {
  const { ref: vueRef } = await import('vue')
  const language = vueRef('en')
  return { usePreferences: () => ({ language }) }
})
vi.mock('@/composables/useRealtimeVoice', async () => {
  const { ref: vueRef } = await import('vue')
  const idle = { connectionState: vueRef('idle'), errorMessage: vueRef(''), disconnectReason: vueRef('') }
  return { useRealtimeVoice: () => ({ ...idle, connect: () => undefined, disconnect: () => undefined }) }
})

import { _resetForTests, useVoiceConversation } from '../useVoiceConversation'

async function say(voice: ReturnType<typeof useVoiceConversation>): Promise<void> {
  voice.startListening()
  m.finished?.(new Blob(['sound']))
}

describe('a voice turn has one language', () => {
  beforeEach(() => {
    _resetForTests()
    chat.store = reactive({ currentSessionId: 'c1', sessions: [{ id: 'c1', messages: [] }] })
    m.asked.length = 0
    m.sent.length = 0
    m.spoken.length = 0
  })

  it.each(['lv', 'en'])('%s goes with the message, the speech and the next turn', async (code) => {
    m.language = code
    const voice = useVoiceConversation()
    await voice.activate()

    await say(voice)

    await vi.waitFor(() => expect(m.spoken[0]).toEqual(['Labdien.', code]))
    expect(m.sent[0]).toMatchObject({ turn_language: code, turn_language_source: 'spoken' })
    await vi.waitFor(() => expect(voice.state.value).toBe('idle'))
    await say(voice)
    await vi.waitFor(() => expect(m.asked).toHaveLength(2))
    expect(m.asked[1][3]).toEqual({ previous: code })
  })
})
