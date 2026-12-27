// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The limit follows a reply's body: it starts again with every part and ends with the body (#23996).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { silenceLimit } from './silenceLimit'

describe('silenceLimit', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('ends when the body has been read to its end, without a call to stop', async () => {
    const silence = silenceLimit(1000)
    const reply = silence.follow(new Response('{"done":true}', { status: 201, headers: { 'x-kept': 'yes' } }))
    expect(vi.getTimerCount()).toBe(1)
    expect(await reply.json()).toEqual({ done: true })
    expect(reply.status).toBe(201)
    expect(reply.headers.get('x-kept')).toBe('yes')
    expect(vi.getTimerCount()).toBe(0)
  })

  it('aborts once nothing has arrived for the limit', () => {
    const { signal } = silenceLimit(1000)
    vi.advanceTimersByTime(999)
    expect(signal.aborted).toBe(false)
    vi.advanceTimersByTime(1)
    expect(signal.aborted).toBe(true)
  })

  it('does not abort after stop', () => {
    const { signal, stop } = silenceLimit(1000)
    stop()
    vi.advanceTimersByTime(5000)
    expect(signal.aborted).toBe(false)
  })
})
