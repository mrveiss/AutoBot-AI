// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #21365: one record of times per spoken reply, without content.

import { describe, it, expect, vi, beforeEach } from 'vitest'

const info = vi.hoisted(() => vi.fn())
vi.mock('@/utils/debugUtils', () => ({ createLogger: () => ({ info }) }))

import * as timing from '../voiceTiming'

const records = () => info.mock.calls.map(([line]) => JSON.parse(String(line).replace('reply timing in ms ', '')))

function heard() {
  timing.textBoundary()
  timing.requestSent()
  timing.firstChunk()
  timing.firstSample(0)
}

describe('voiceTiming', () => {
  let now = 0
  beforeEach(() => {
    timing.speechEnded()
    heard() // closes whatever the test before left open
    info.mockClear()
    now = 0
    vi.spyOn(performance, 'now').mockImplementation(() => (now += 10))
  })

  it('writes one record per reply, in the order of the marks and without content', () => {
    timing.speechEnded()
    timing.transcriptReady()
    timing.turnSent()
    timing.replyText()
    heard()
    heard() // a later sentence of the same reply

    expect(records()).toEqual([
      { speechEnd: 0, transcript: 10, firstToken: 20, boundary: 30, requestSent: 40, firstChunk: 50, firstSample: 60 },
    ])
  })

  it('keeps one record for a turn whose reply has several messages', () => {
    timing.speechEnded()
    timing.transcriptReady()
    timing.turnSent()
    timing.replyText() // a preamble
    timing.textBoundary()
    timing.replyText() // the answer, after a tool
    timing.requestSent()
    timing.firstChunk()
    timing.firstSample(0)

    expect(records()).toHaveLength(1)
    expect(Object.keys(records()[0])).toEqual([
      'speechEnd', 'transcript', 'firstToken', 'boundary', 'requestSent', 'firstChunk', 'firstSample',
    ])
    expect(records()[0].firstToken).toBe(20) // the preamble's, not the answer's
  })

  it('starts no second record for a message that follows the first one heard', () => {
    timing.turnSent()
    timing.replyText()
    heard()
    timing.replyText()
    heard()

    expect(records()).toHaveLength(1)
  })

  it('gives a typed turn nothing of a spoken turn that had no transcript', () => {
    timing.speechEnded()
    timing.turnSent()
    timing.replyText()
    heard()

    expect(records()[0]).not.toHaveProperty('speechEnd')
  })

  it('begins a typed reply at its first text', () => {
    timing.turnSent()
    timing.replyText()
    heard()

    expect(Object.keys(records()[0])).toEqual(['firstToken', 'boundary', 'requestSent', 'firstChunk', 'firstSample'])
  })

  it('writes nothing for a reply stopped before it was heard', () => {
    timing.turnSent()
    timing.replyText()
    timing.textBoundary()
    timing.replyStopped()
    timing.requestSent()
    timing.firstChunk()
    timing.firstSample(0)

    expect(info).not.toHaveBeenCalled()
  })
})
