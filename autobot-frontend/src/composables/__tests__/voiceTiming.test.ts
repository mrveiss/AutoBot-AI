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
    timing.replyText('m1')
    heard()
    heard() // a later sentence of the same reply

    expect(records()).toEqual([
      { speechEnd: 0, transcript: 10, firstToken: 20, boundary: 30, requestSent: 40, firstChunk: 50, firstSample: 60 },
    ])
  })

  it('begins a typed reply at its first text', () => {
    timing.replyText('m2')
    heard()

    expect(Object.keys(records()[0])).toEqual(['firstToken', 'boundary', 'requestSent', 'firstChunk', 'firstSample'])
  })

  it('writes nothing for a reply stopped before it was heard', () => {
    timing.replyText('m3')
    timing.textBoundary()
    timing.replyStopped()
    timing.requestSent()
    timing.firstChunk()
    timing.firstSample(0)

    expect(info).not.toHaveBeenCalled()
  })
})
