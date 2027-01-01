// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24385: a chosen voice that is not offered gives way to the default one, over HTTP and over the socket, and a
// person the voice connection refuses is told once and not asked for again.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const selectedVoiceId = ref('')
const selectVoice = vi.fn((id: string) => void (selectedVoiceId.value = id))
// mockReset (vitest.config.ts) wipes mockResolvedValue() between tests; vi.fn(impl) keeps its implementation.
const fetchPersonalityVoice = vi.fn(() => Promise.resolve(undefined))
const token = ref('first')
let signIns = 0

vi.mock('@/composables/voiceOutputNotices', () => ({
  NOTICE_COOLDOWN: 30_000,
  hasVoicesAvailable: vi.fn(() => Promise.resolve(true)),
  notifyNoVoices: vi.fn(),
  notifySpeechUnavailable: vi.fn(),
  notifySpeechNotPermitted: vi.fn(),
  notifyVoiceNotOffered: vi.fn(),
  notifyTapToEnableAudio: vi.fn(),
}))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({
    voices: ref([{ id: 'alba' }]),
    selectedVoiceId,
    effectiveVoiceId: selectedVoiceId,
    selectVoice,
    fetchPersonalityVoice,
  }),
}))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('en') }) }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', token.value] }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api', getBackendWsUrl: () => 'ws://test' }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import {
  notifySpeechNotPermitted,
  notifySpeechUnavailable,
  notifyVoiceNotOffered,
} from '@/composables/voiceOutputNotices'
import { useVoiceOutput } from '../useVoiceOutput'
import { sentenceEnded, sentenceSent, sentenceStarted } from '../voiceSocketSentences'

class FakeWebSocket {
  static OPEN = 1
  static made: FakeWebSocket[] = []
  static opens = true
  readyState = 1
  onopen: (() => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  sent: { voice_id?: string; sentence_id?: string }[] = []
  constructor() {
    FakeWebSocket.made.push(this)
    if (FakeWebSocket.opens) setTimeout(() => this.onopen?.(), 0)
  }
  send(frame: string) {
    this.sent.push(JSON.parse(frame))
  }
  close = vi.fn()
}

const refusedVoice = { ok: false, status: 403, text: async () => '{"detail":{"code":"voice.not_offered"}}' }
const noRight = { ok: false, status: 403, text: async () => '{"message":"Permission denied to synthesize voice."}' }
const unavailable = { ok: false, status: 503 }

const posted = (): unknown[] =>
  vi.mocked(fetchWithAuth).mock.calls.map(([, init]) => (init!.body as FormData).get('voice_id'))

describe('useVoiceOutput — what the server does not offer this person', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    useVoiceOutput().stopSpeaking()
    FakeWebSocket.made.forEach((socket) => socket.onclose?.({ code: 1000 })) // none is open from before
    vi.clearAllMocks()
    FakeWebSocket.made = []
    FakeWebSocket.opens = true
    token.value = `sign-in ${++signIns}`
    selectedVoiceId.value = 'own00001'
  })

  it('says the reply over HTTP in the default voice when the chosen one is refused', async () => {
    vi.mocked(fetchWithAuth)
      .mockResolvedValueOnce(refusedVoice as unknown as Response)
      .mockResolvedValue(unavailable as unknown as Response)

    await useVoiceOutput().speak('hello', true)

    expect(posted()).toEqual(['own00001', null])
    expect(selectVoice).toHaveBeenCalledWith('')
    expect(fetchPersonalityVoice).toHaveBeenCalled()
    expect(notifyVoiceNotOffered).toHaveBeenCalledTimes(1)
  })

  it('says a sentence the socket refuses the voice of once over HTTP, without naming a voice', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValue(unavailable as unknown as Response)
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('hello')
    const socket = FakeWebSocket.made[0]

    socket.onmessage?.({
      data: JSON.stringify({ type: 'error', code: 'voice.not_offered', sentence_id: socket.sent[0].sentence_id }),
    })
    await vi.waitFor(() => expect(posted()).toEqual([null]))
    await new Promise((resolve) => setTimeout(resolve, 0)) // the HTTP turn is over

    expect(selectedVoiceId.value).toBe('')
    await speakStreaming('again')
    expect(socket.sent[1].voice_id).toBe('')
  })

  it('says a "speak" that cannot be sent in the voice it was asked in', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValue(unavailable as unknown as Response)
    const sending = useVoiceOutput().sendVoiceFrame({ type: 'speak', text: 'hello', voice_id: 'own00001' })
    selectedVoiceId.value = 'other001'
    FakeWebSocket.made[0].onclose?.({ code: 1006 })
    await sending

    await vi.waitFor(() => expect(posted()).toEqual(['own00001']))
  })

  it('closes the connection with its sign-in, and the next one gets its own', async () => {
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('one')
    const ended = FakeWebSocket.made[0]

    token.value = 'another'
    expect(ended.close).toHaveBeenCalledTimes(1)
    ended.onclose?.({ code: 4003 }) // its refusal says nothing about the one signed in now
    await speakStreaming('two')

    expect(FakeWebSocket.made).toHaveLength(2)
    expect(FakeWebSocket.made[1].sent).toHaveLength(1)
    expect(fetchWithAuth).not.toHaveBeenCalled() // what the ended sign-in asked for is not said to another
    expect(notifySpeechNotPermitted).not.toHaveBeenCalled()
    expect(notifySpeechUnavailable).not.toHaveBeenCalled()
  })

  it('gives up a connection still being made when its sign-in ends', async () => {
    FakeWebSocket.opens = false
    const { speakStreaming } = useVoiceOutput()
    const sending = speakStreaming('one')
    await vi.waitFor(() => expect(FakeWebSocket.made).toHaveLength(1))

    token.value = 'another-while-connecting'
    await sending

    expect(FakeWebSocket.made[0].close).toHaveBeenCalledTimes(1)
    expect(FakeWebSocket.made[0].sent).toEqual([])
    expect(fetchWithAuth).not.toHaveBeenCalled()
  })

  it('stops after one notice when speech is refused over HTTP', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValue(noRight as unknown as Response)
    const { speak, speakStreaming } = useVoiceOutput()

    await speak('one', true)
    await speak('two', true)
    await speakStreaming('three')

    expect(fetchWithAuth).toHaveBeenCalledTimes(1)
    expect(FakeWebSocket.made).toHaveLength(0)
    expect(notifySpeechNotPermitted).toHaveBeenCalledTimes(1)
    expect(notifySpeechUnavailable).not.toHaveBeenCalled()
  })

  it('does not close the audio of another sentence on the end of one that never started', () => {
    sentenceSent('a', { text: 'one', voiceId: '', language: '' })
    sentenceSent('b', { text: 'two', voiceId: '', language: '' })
    sentenceStarted('a')

    expect(sentenceEnded('b')).toBe(false)
    expect(sentenceEnded('a')).toBe(true)
  })

  it('stops after one notice when the connection is refused, until another sign-in', async () => {
    const { speakStreaming, speak } = useVoiceOutput()
    await speakStreaming('one')
    FakeWebSocket.made[0].onclose?.({ code: 4003 })

    await speakStreaming('two')
    await speak('three', true)

    expect(notifySpeechNotPermitted).toHaveBeenCalledTimes(1)
    expect(notifySpeechUnavailable).not.toHaveBeenCalled()
    expect(FakeWebSocket.made).toHaveLength(1)
    expect(fetchWithAuth).not.toHaveBeenCalled()

    token.value = 'second'
    await speakStreaming('four')
    expect(FakeWebSocket.made).toHaveLength(2)
  })
})
