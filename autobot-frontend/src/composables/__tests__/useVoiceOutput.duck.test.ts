// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #16805: ducking lowers what is sounding and stops nothing.

import { describe, it, expect, vi } from 'vitest'
import { ref } from 'vue'

vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({ effectiveVoiceId: ref('v1') }) }))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('en') }) }))
vi.mock('@/composables/voiceOutputNotices', () => ({ notifySpeechUnavailable: vi.fn(), notifyTapToEnableAudio: vi.fn() }))

import { useVoiceOutput } from '../useVoiceOutput'

const gains: { gain: { value: number }; connect: () => void }[] = []
const sources: { stop: ReturnType<typeof vi.fn> }[] = []

class FakeAudioContext {
  currentTime = 0
  destination = {}
  state = 'running'
  resume = () => Promise.resolve()
  decodeAudioData = () => Promise.resolve({ duration: 1 })
  createBufferSource = () => {
    const source = { buffer: null, onended: null, connect() {}, start() {}, stop: vi.fn() }
    sources.push(source)
    return source
  }
  createGain = () => {
    const node = { gain: { value: 1 }, connect() {} }
    gains.push(node)
    return node
  }
}

describe('useVoiceOutput: ducking', () => {
  it('holds a duck asked for before any audio, turns the one gain down and back, and a stop restores it', async () => {
    vi.stubGlobal('AudioContext', FakeAudioContext)
    const { playAudioChunk, duckSpeech, stopSpeaking, isSpeaking } = useVoiceOutput()
    duckSpeech(true)
    playAudioChunk(btoa('wav'))
    await vi.waitFor(() => expect(isSpeaking.value).toBe(true))
    const master = gains[1] // the first is the source's own gain
    expect(master.gain.value).toBeLessThan(0.5)
    duckSpeech(false)

    duckSpeech(true)
    expect(master.gain.value).toBeLessThan(0.5)
    expect(sources[0].stop).not.toHaveBeenCalled()
    duckSpeech(false)
    expect(master.gain.value).toBe(1)

    duckSpeech(true)
    stopSpeaking()
    expect(master.gain.value).toBe(1)
  })
})
