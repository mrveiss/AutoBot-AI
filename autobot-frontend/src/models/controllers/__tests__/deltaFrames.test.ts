// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #23258: the delta frame contract (#23257): append in seq order, replace on final/replace, cumulative fallback.
import { describe, it, expect, vi } from 'vitest'
const warn = vi.hoisted(() => vi.fn())
vi.mock('@/utils/debugUtils', () => ({ createLogger: () => ({ warn, error: vi.fn(), info: vi.fn(), debug: vi.fn() }) }))

import { DeltaAssembler, MAX_WAITING_FRAMES } from '../deltaFrames'

const delta = (seq: number, content: string) => ({ content, metadata: { content_mode: 'delta', seq } })
const final = (seq: number, content: string) => ({ content, metadata: { content_mode: 'final', seq } })

describe('DeltaAssembler', () => {
  it('appends deltas in order', () => {
    const a = new DeltaAssembler()
    expect(a.apply('m', delta(1, 'Hel'))).toBe('Hel')
    expect(a.apply('m', delta(2, 'lo'))).toBe('Hello')
  })

  it('buffers an out-of-order delta until the gap fills', () => {
    const a = new DeltaAssembler()
    a.apply('m', delta(1, 'a'))
    expect(a.apply('m', delta(3, 'c'))).toBeNull()
    expect(a.apply('m', delta(4, 'd'))).toBeNull()
    expect(a.apply('m', delta(2, 'b'))).toBe('abcd')
  })

  it('drops a duplicate seq, applied or still waiting', () => {
    const a = new DeltaAssembler()
    a.apply('m', delta(1, 'a'))
    expect(a.apply('m', delta(1, 'a'))).toBeNull()
    a.apply('m', delta(3, 'c'))
    expect(a.apply('m', delta(3, 'c'))).toBeNull()
    expect(a.apply('m', delta(2, 'b'))).toBe('abc')
  })

  it('replaces with the final frame and ignores a late delta', () => {
    const a = new DeltaAssembler()
    a.apply('m', delta(1, 'draft'))
    expect(a.apply('m', final(2, 'Final text'))).toBe('Final text')
    expect(a.apply('m', delta(3, 'late'))).toBeNull()
  })

  it('replaces on a replace frame, also one after the final', () => {
    const a = new DeltaAssembler()
    a.apply('m', delta(1, 'a'))
    a.apply('m', final(2, 'a'))
    expect(a.apply('m', { content: 'whole', metadata: { content_mode: 'replace', after_final: true } })).toBe('whole')
  })

  it('keeps each message id apart', () => {
    const a = new DeltaAssembler()
    a.apply('m1', delta(1, 'one'))
    expect(a.apply('m2', delta(1, 'two'))).toBe('two')
    expect(a.apply('m1', delta(2, '!'))).toBe('one!')
  })

  it('treats a frame without content_mode as cumulative (backend without #23257)', () => {
    const a = new DeltaAssembler()
    expect(a.apply('m', { content: 'Hello' })).toBe('Hello')
    expect(a.apply('m', { content: 'Hello world', metadata: {} })).toBe('Hello world')
  })

  it('a lost seq followed by final shows the final text', () => {
    const a = new DeltaAssembler()
    a.apply('m', delta(1, 'a'))
    expect(a.apply('m', delta(3, 'c'))).toBeNull() // seq 2 never arrives
    expect(a.apply('m', final(4, 'abc!'))).toBe('abc!')
  })

  it('appends a delta with no seq in arrival order', () => {
    const a = new DeltaAssembler()
    a.apply('m', { content: 'x', metadata: { content_mode: 'delta' } })
    expect(a.apply('m', { content: 'y', metadata: { content_mode: 'delta' } })).toBe('xy')
  })

  it('consumes an empty delta so the next seq is not held back', () => {
    const a = new DeltaAssembler()
    expect(a.apply('m', delta(1, ''))).toBe('')
    expect(a.apply('m', delta(2, 'a'))).toBe('a')
  })

  it('stops holding frames past the cap and still takes the final', () => {
    const a = new DeltaAssembler()
    for (let i = 0; i < MAX_WAITING_FRAMES + 10; i++) a.apply('m', delta(i + 2, 'x')) // seq 1 never arrives
    warn.mockClear()
    a.reportUnfinished()
    const { seqs } = warn.mock.calls.at(-1)![1] as { seqs: number[] }
    expect(seqs).toHaveLength(MAX_WAITING_FRAMES)
    expect(a.apply('m', final(999, 'whole'))).toBe('whole')
  })

  it('reports only a message that is open with frames past a gap', () => {
    const a = new DeltaAssembler()
    a.apply('open', delta(1, 'a'))
    a.apply('open', delta(3, 'c'))
    a.apply('done', delta(2, 'b'))
    a.apply('done', final(3, 'b'))
    warn.mockClear()
    a.reportUnfinished()
    const keys = warn.mock.calls.map((c) => (c[1] as { key: string }).key)
    expect(keys).toEqual(['open'])
  })
})
