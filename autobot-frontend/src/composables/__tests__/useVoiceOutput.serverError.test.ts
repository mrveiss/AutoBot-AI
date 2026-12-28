// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #13299: the server's error frame for one sentence used to be logged only, so the sentence was silent.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const { mockUnavailable } = vi.hoisted(() => ({ mockUnavailable: vi.fn() }))

vi.mock('@/composables/voiceOutputNotices', () => ({
  NOTICE_COOLDOWN: 30_000,
  hasVoicesAvailable: vi.fn().mockResolvedValue(true),
  notifyNoVoices: vi.fn(),
  notifySpeechUnavailable: mockUnavailable,
}))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({ voices: ref([{ id: 'v1' }]), effectiveVoiceId: ref('v1') }),
}))
vi.mock('@/composables/usePreferences', () => ({
  usePreferences: () => ({ language: ref('en') }),
}))
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: vi.fn().mockResolvedValue({ ok: false, status: 503 }),
}))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({
  buildAuthenticatedWsSubprotocols: () => ['bearer', 'test-token'],
}))
vi.mock('@/config/ssot-config', () => ({
  getApiBase: () => '/api',
  getBackendWsUrl: () => 'ws://test',
}))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useVoiceOutput } from '../useVoiceOutput'

class FakeWebSocket {
  static OPEN = 1
  static last: FakeWebSocket | null = null
  readyState = 1
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  constructor() {
    FakeWebSocket.last = this
    setTimeout(() => this.onopen?.(), 0)
  }
  send() {}
  close() {}
}

function serverSend(msg: Record<string, unknown>): void {
  FakeWebSocket.last?.onmessage?.({ data: JSON.stringify(msg) })
}

/** The texts asked for over HTTP, in order. */
function saidOverHttp(): unknown[] {
  return vi.mocked(fetchWithAuth).mock.calls.map(([, init]) => (init!.body as FormData).get('text'))
}

function fails(text: string, audioSent: boolean): void {
  serverSend({ type: 'tts_start', text })
  serverSend({ type: 'error', code: 'voice.speech_unavailable', text, audio_sent: audioSent })
  serverSend({ type: 'tts_end' })
}

describe('useVoiceOutput — a sentence the server could not speak (#13299)', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    useVoiceOutput().stopSpeaking()
    vi.clearAllMocks()
  })

  it('is said over HTTP after the sentences already sent, with what came later behind it', async () => {
    const { speakStreaming } = useVoiceOutput()
    await speakStreaming('one')
    await speakStreaming('two')

    fails('one', false)
    await speakStreaming('three')
    expect(saidOverHttp()).toEqual([])

    serverSend({ type: 'tts_start', text: 'two' })
    serverSend({ type: 'tts_end' })

    await vi.waitFor(() => expect(saidOverHttp()).toEqual(['one', 'three']))
    expect(mockUnavailable).toHaveBeenCalled() // the second attempt failed too, and that is said
  })

  it('says nothing for a sentence sent before the last stop', async () => {
    await useVoiceOutput().speakStreaming('old')
    useVoiceOutput().stopSpeaking()

    fails('old', false)
    fails('old', true)

    expect(saidOverHttp()).toEqual([])
    expect(mockUnavailable).not.toHaveBeenCalled()
  })

  it('keeps the frame of a failed sentence from subscribers, so no banner stands beside the retry', async () => {
    const heard: unknown[] = []
    const stop = useVoiceOutput().subscribeVoiceMessages((msg: { type?: string }) => heard.push(msg.type))
    await useVoiceOutput().speakStreaming('quiet')

    fails('quiet', false)
    serverSend({ type: 'error', message: 'another failure' })
    stop()

    expect(heard).toEqual(['tts_start', 'tts_end', 'error'])
  })

  it('reports a sentence that broke off after some audio, and does not repeat it', async () => {
    await useVoiceOutput().speakStreaming('cut')

    fails('cut', true)

    expect(mockUnavailable).toHaveBeenCalledTimes(1)
    expect(saidOverHttp()).toEqual([])
  })
})
