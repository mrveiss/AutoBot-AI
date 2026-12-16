// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #23258: the delta frame contract (#23257): append in seq order, replace on final/replace, cumulative fallback.
import { describe, it, expect } from 'vitest'
import { DeltaAssembler } from '../deltaFrames'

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
})
