// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What the live channel does while the slot of its dropped connection is still held (#22986).

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { ref } from 'vue'

const m = vi.hoisted(() => ({
  open: vi.fn(),
  notice: vi.fn(),
}))
vi.mock('@/composables/bargeInMonitor', () => ({
  openBargeInMonitor: m.open,
  closeBargeInMonitor: () => undefined,
  listenPcm: () => undefined,
}))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))
vi.mock('@/config/ssot-config', () => ({ getBackendWsUrl: () => 'ws://test' }))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: { value: 'en' } }) }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ currentSessionId: 'c1', sessions: [] }) }))
vi.mock('@/composables/localSpeech', () => ({ isMicRefusal: () => false }))
vi.mock('@/composables/voiceOutputNotices', () => ({ notifyLiveAudioUnavailable: m.notice }))

import { createStreamRecognition, type StreamHooks } from '../voiceStreamRecognition'
import { FakeAudioSocket } from './voiceAudioSocketFake'

const ws = () => FakeAudioSocket.last()

function channel() {
  const hooks = {
    mode: ref('hands-free'),
    state: ref('idle'),
    errorMessage: ref(''),
    audioLevel: ref(0),
    silenceThreshold: ref(800),
    currentTranscript: ref(''),
    hold: { quiet: vi.fn(), nothing: vi.fn(), expecting: vi.fn() },
    replies: { overheard: false, following: false },
    say: (key: string) => key,
    onVoice: () => undefined,
    changed: () => undefined,
    fallBack: () => undefined,
  }
  return createStreamRecognition(hooks as unknown as StreamHooks)
}

describe('voiceStreamRecognition (#22986)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    m.open.mockResolvedValue(undefined)
    FakeAudioSocket.made = []
    vi.stubGlobal('WebSocket', FakeAudioSocket)
    vi.stubGlobal('AudioWorkletNode', class {})
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('waits as long as the server may hold its dropped session, then gives the channel up', async () => {
    const stream = channel()
    await stream.start()
    ws().open()
    ws().say({ type: 'ready' })
    ws().end(1006)
    await vi.advanceTimersByTimeAsync(500)

    for (let i = 0; i < 7; i++) {
      ws().end(4029, 'voice.too_many_sessions')
      await vi.advanceTimersByTimeAsync(10000)
    }
    expect(m.notice).not.toHaveBeenCalled()
    ws().end(4029, 'voice.too_many_sessions')

    expect(m.notice).toHaveBeenCalledTimes(1)
  })
})
