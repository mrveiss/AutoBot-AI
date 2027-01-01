// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach } from 'vitest'

const m = vi.hoisted(() => ({ open: vi.fn(), addModule: vi.fn() }))
vi.mock('@/composables/micCapture', () => ({ openMicStream: m.open }))

import { closeBargeInMonitor, openBargeInMonitor } from '../bargeInMonitor'

const track = { stop: vi.fn() }
const open = () => openBargeInMonitor(() => 300, () => undefined)

describe('bargeInMonitor', () => {
  beforeEach(() => {
    closeBargeInMonitor()
    vi.clearAllMocks()
    m.open.mockResolvedValue({ getTracks: () => [track] })
    m.addModule.mockResolvedValue(undefined)
    vi.stubGlobal('AudioContext', class {
      sampleRate = 48000
      audioWorklet = { addModule: m.addModule }
      createMediaStreamSource = () => ({ connect: () => undefined })
      close = () => Promise.resolve()
    })
    vi.stubGlobal('AudioWorkletNode', class {
      port = { onmessage: null }
      disconnect = () => undefined
    })
  })

  it('opens one microphone for two calls at once', async () => {
    await Promise.all([open(), open()])

    expect(m.open).toHaveBeenCalledTimes(1)
  })

  it('lets go of everything when the worklet cannot be loaded, and opens at the next call', async () => {
    m.addModule.mockRejectedValueOnce(new Error('no worklet'))

    await expect(open()).rejects.toThrow('no worklet')
    expect(track.stop).toHaveBeenCalled()
    await open()

    expect(m.open).toHaveBeenCalledTimes(2)
  })
})
