// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The microphone of the page's own detector (#22986): its loss is said, and it is not left open.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const m = vi.hoisted(() => ({
  open: vi.fn(),
  destroy: vi.fn(),
  fails: false,
}))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    // The real one opens its stream while it loads, and keeps it open when the load then fails.
    new: async (options: { getStream: () => Promise<MediaStream> }) => {
      await options.getStream()
      if (m.fails) throw new Error('no worklet')
      return { start: () => undefined, destroy: m.destroy }
    },
  },
}))
vi.mock('@/composables/micCapture', () => ({ canOpenMic: () => true, openMicStream: m.open }))
vi.mock('@/composables/localSpeech', () => ({ isMicRefusal: () => false, transcribeSpeech: vi.fn() }))

import { createOwnRecognition, type OwnRecognitionHooks } from '../voiceOwnRecognition'

const track = { stop: vi.fn(), muted: false, onended: null as (() => void) | null }

function recognition(mode: 'hands-free' | 'full-duplex') {
  const hooks = {
    mode: ref(mode),
    state: ref('idle'),
    isActive: ref(true),
    errorMessage: ref(''),
    audioLevel: ref(0),
    silenceThreshold: ref(800),
    currentTranscript: ref(''),
    micAccessAvailable: ref(true),
    hold: { quiet: vi.fn(), expecting: vi.fn() },
    replies: { overheard: false, following: false },
    recogniserOpen: () => false,
    say: (key: string) => key,
  }
  return { own: createOwnRecognition(hooks as unknown as OwnRecognitionHooks), hooks }
}

const MODES = ['hands-free', 'full-duplex'] as const

describe('the detector\'s microphone (#22986)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    m.fails = false
    track.onended = null
    m.open.mockResolvedValue({ getTracks: () => [track] })
  })

  it.each(MODES)('says a lost track in %s, and stops the detector', async (mode) => {
    const { own, hooks } = recognition(mode)
    await own.start()

    track.onended!()

    expect(hooks.errorMessage.value).toBe('micLost')
    expect(hooks.state.value).toBe('idle')
    expect(m.destroy).toHaveBeenCalled()
    expect(track.stop).toHaveBeenCalled()
  })

  it.each(MODES)('leaves no open track when the %s detector fails to load', async (mode) => {
    m.fails = true
    const { own } = recognition(mode)

    await own.start()

    expect(track.stop).toHaveBeenCalled()
    expect(track.onended).toBeNull()
  })

  it('closes a microphone that opens after the detector was stopped', async () => {
    let opened: (stream: unknown) => void = () => undefined
    m.open.mockReturnValue(new Promise((resolve) => { opened = resolve }))
    const { own } = recognition('hands-free')
    const starting = own.start()
    await vi.waitFor(() => expect(m.open).toHaveBeenCalled())

    own.stop()
    opened({ getTracks: () => [track] })
    await starting

    expect(track.stop).toHaveBeenCalled()
    expect(track.onended).toBeNull()
  })
})
