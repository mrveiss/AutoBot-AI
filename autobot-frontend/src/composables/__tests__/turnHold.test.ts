// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createTurnHold } from '../turnHold'

const send = vi.fn()
const dropped = vi.fn()
let chat = 'c1'
const held = () => createTurnHold({ send, dropped, mark: () => chat }, 100, 300)

describe('createTurnHold (#13105)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    chat = 'c1'
  })
  afterEach(() => vi.useRealTimers())

  it('joins the rest of a sentence to its beginning', () => {
    const hold = held()
    expect(hold.take('set it to', 'en')).toBe('')
    expect(hold.take('250', 'en')).toBe('set it to 250')
    vi.advanceTimersByTime(1000)
    expect(send).not.toHaveBeenCalled()
  })

  it('sends the words as they are when no more come', () => {
    held().take('set it to', 'en')
    vi.advanceTimersByTime(99)
    expect(send).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    expect(send).toHaveBeenCalledWith('set it to')
  })

  it('never waits past the limit, however long the person seems to talk', () => {
    const hold = held()
    hold.take('and', 'en')
    hold.speaking()
    vi.advanceTimersByTime(299)
    expect(send).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    expect(send).toHaveBeenCalledWith('and')
  })

  it('holds nothing in a language without a list, and keeps later speech only when asked', () => {
    const hold = held()
    hold.speaking()
    expect(hold.take('set it to', 'lv')).toBe('set it to')
    hold.defer(new Blob(), false)
    expect(hold.next()).toBeUndefined()
    hold.defer(new Blob(), true)
    expect(hold.waiting).toBe(true)
  })

  it('hands over the words of a chat that was switched, instead of sending them', () => {
    held().take('set it to', 'en')
    chat = 'c2'
    vi.advanceTimersByTime(100)
    expect(send).not.toHaveBeenCalled()
    expect(dropped).toHaveBeenCalledWith('set it to')
  })

  it('hands over the words when the turn is given up, and sends them when the person ends it', () => {
    const hold = held()
    hold.take('set it to', 'en')
    hold.drop()
    expect(dropped).toHaveBeenCalledWith('set it to')

    hold.take('open the', 'en')
    hold.flush()
    expect(send).toHaveBeenCalledWith('open the')
    vi.advanceTimersByTime(1000)
    expect(send).toHaveBeenCalledTimes(1)
  })
})

describe('createTurnHold: words still to come from the server (#22986)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    chat = 'c1'
  })
  afterEach(() => vi.useRealTimers())

  it('waits for them, and sends the whole', () => {
    const hold = held()
    hold.expecting(true)
    expect(hold.take('set it to.', 'en')).toBe('')
    vi.advanceTimersByTime(200)
    expect(send).not.toHaveBeenCalled()

    hold.expecting(false)
    expect(hold.take('250', 'en')).toBe('set it to. 250')
  })

  it('sends what it holds once no more is coming', () => {
    const hold = held()
    hold.expecting(true)
    hold.take('Turn it up.', 'en')

    hold.expecting(false)
    vi.advanceTimersByTime(0)

    expect(send).toHaveBeenCalledWith('Turn it up.')
  })

  it('holds a cut piece in any language, past the usual limit, until the rest is taken', () => {
    const hold = held()
    hold.speaking()
    hold.goesOn()
    expect(hold.take('ļoti garš', 'lv')).toBe('')
    vi.advanceTimersByTime(1000)
    expect(send).not.toHaveBeenCalled()

    hold.transcribing()
    expect(hold.take('teikums', 'lv')).toBe('ļoti garš teikums')
  })

  it('sends a cut piece whose rest comes to nothing', () => {
    const hold = held()
    hold.speaking()
    hold.goesOn()
    hold.take('ļoti garš', 'lv')

    hold.quiet()
    vi.advanceTimersByTime(0)

    expect(send).toHaveBeenCalledWith('ļoti garš')
  })
})

describe('whether words are held (#20976)', () => {
  it('is no longer so once their chat has moved on, before anything else is said', () => {
    let mark = 'chat:0'
    const hold = createTurnHold({ send: vi.fn(), dropped: vi.fn(), mark: () => mark }, 100, 300)
    expect(hold.take('remind me to', 'en')).toBe('')
    expect(hold.holding).toBe(true)

    mark = 'chat:1'

    expect(hold.holding).toBe(false)
    hold.drop()
  })
})
