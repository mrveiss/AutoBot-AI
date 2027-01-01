// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #16805: a message is replaced only by a later one the server accepted, in whatever order the answers come.
import { describe, it, expect } from 'vitest'
import { ActiveStreams } from '../activeStreams'

const three = () => {
  const streams = new ActiveStreams()
  return [streams.beginMessage('a'), streams.beginMessage('a'), streams.beginMessage('a')]
}

describe('which message replaced which', () => {
  it.each([
    ['both later ones fail, the second first', [[1, false], [2, false]], false],
    ['both later ones fail, the third first', [[2, false], [1, false]], false],
    ['the third fails, then the second is accepted', [[2, false], [1, true]], true],
    ['the second fails, then the third is accepted', [[1, false], [2, true]], true],
  ] as const)('%s', async (_name, answers, expected) => {
    const sent = three()
    const verdict = sent[0].replaced()
    for (const [which, accepted] of answers) sent[which].answered(accepted)
    expect(await verdict).toBe(expected)
  })

  it('the first report counts, and another chat replaces nothing', async () => {
    const streams = new ActiveStreams()
    const first = streams.beginMessage('a')
    streams.beginMessage('b').answered(true)
    expect(await first.replaced()).toBe(false)
    const later = streams.beginMessage('a')
    later.answered(true)
    later.answered(false)
    expect(await first.replaced()).toBe(true)
  })
})

describe('telling a message that it was replaced (#22987)', () => {
  it('tells the earlier messages once, when a later one is accepted and not when it is rejected', () => {
    const streams = new ActiveStreams()
    const told: string[] = []
    const first = streams.beginMessage('a')
    first.onReplaced(() => told.push('first'))
    streams.beginMessage('b').answered(true)
    streams.beginMessage('a').answered(false)
    first.answered(true) // its own acceptance replaces nothing of itself
    expect(told).toEqual([])

    streams.beginMessage('a').answered(true)
    streams.beginMessage('a').answered(true)
    expect(told).toEqual(['first'])
  })
})
