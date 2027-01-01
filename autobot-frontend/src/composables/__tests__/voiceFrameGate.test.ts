// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createFrameGate, type Taking } from '../voiceFrameGate'

const send = vi.fn()
const drop = vi.fn()

describe('voiceFrameGate (#22986)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
  })
  afterEach(() => vi.useRealTimers())

  function through(gate: ReturnType<typeof createFrameGate>, taking: Taking, count: number): void {
    for (let i = 0; i < count; i++) {
      gate.pass(new ArrayBuffer(3200), taking, true)
      vi.advanceTimersByTime(100)
    }
  }

  it('keeps what a voice in the cooldown released when all is taken again', () => {
    const gate = createFrameGate(send, drop)
    through(gate, 'tail', 6) // the sixth lies after the echo's time, and releases the six
    expect(send).toHaveBeenCalledTimes(6)

    through(gate, 'open', 2) // the server hears speech, or the cooldown ends

    expect(drop).toHaveBeenCalledTimes(1) // on entering the cooldown, never after the release
    expect(send).toHaveBeenCalledTimes(8)
    expect(new Set(send.mock.calls.map(([frame]) => frame)).size).toBe(8)
  })

  it.each(['reply', 'waiting', 'tail'] as const)('has the server forget when sending stops for %s', (next) => {
    const gate = createFrameGate(send, drop)
    through(gate, 'open', 1)

    through(gate, next, 2)

    expect(drop).toHaveBeenCalledTimes(1)
    expect(send).toHaveBeenCalledTimes(1)
  })
})
