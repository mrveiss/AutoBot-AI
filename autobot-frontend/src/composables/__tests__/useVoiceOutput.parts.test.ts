// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24405: a text longer than one request may speak is read aloud in parts, in order, over the socket.

import { describe, it, expect, vi } from 'vitest'
import { ref } from 'vue'

vi.mock('@/composables/voiceTextLimit', () => ({ speechTextLimit: async () => 20, textRefused: vi.fn() }))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({ voices: ref([{ id: 'v1' }]), fetchVoices: vi.fn(), effectiveVoiceId: ref('v1') }),
}))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('en') }) }))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api', getBackendWsUrl: () => 'ws://test' }))

import { useVoiceOutput } from '../useVoiceOutput'

const sent: { type: string; text?: string }[] = []

class FakeWebSocket {
  static OPEN = 1
  readyState = 1
  onopen: (() => void) | null = null
  constructor() {
    setTimeout(() => this.onopen?.(), 0)
  }
  send(frame: string) {
    sent.push(JSON.parse(frame))
  }
  close() {}
}

describe('useVoiceOutput: a long text in parts', () => {
  it('opens the connection before there is a sentence to send (#21365)', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    const { prepareSpeech, wsConnected } = useVoiceOutput()

    prepareSpeech()

    await vi.waitFor(() => expect(wsConnected.value).toBe(true))
    expect(sent).toEqual([])
  })

  it('sends each part as its own sentence, none over the limit', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    const { speakStreaming, stopSpeaking } = useVoiceOutput()

    await speakStreaming('One two. Three four. Five six.')

    expect(sent.map((frame) => [frame.type, frame.text])).toEqual([
      ['speak_sentence', 'One two. Three four.'],
      ['speak_sentence', 'Five six.'],
    ])
    stopSpeaking()
  })
})
