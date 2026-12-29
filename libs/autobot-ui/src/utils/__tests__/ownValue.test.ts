// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The lookup in a plain table by a key from outside (#24005).

import { describe, expect, it } from 'vitest'
import { computed, reactive } from 'vue'
import { ownValue } from '../ownValue'

const ICONS: Record<string, string> = { ok: 'check' }

describe('ownValue', () => {
  it.each(['constructor', 'toString', '__proto__', 'hasOwnProperty'])('gives the fallback for %s', (key) => {
    expect(ownValue(ICONS, key, 'question')).toBe('question')
  })

  it('gives what the table holds, and the fallback for a missing key', () => {
    expect(ownValue(ICONS, 'ok', 'question')).toBe('check')
    expect(ownValue(ICONS, 'gone', 'question')).toBe('question')
  })

  it('keeps a stored zero, false and empty text, and replaces a stored null', () => {
    const table: Record<string, unknown> = { zero: 0, no: false, empty: '', none: null }
    expect(['zero', 'no', 'empty', 'none'].map((key) => ownValue(table, key, 'fallback'))).toEqual([0, false, '', 'fallback'])
  })

  it('takes a missing table and a missing key', () => {
    expect(ownValue(undefined as Record<string, string> | undefined, 'ok', 'question')).toBe('question')
    expect(ownValue(ICONS, undefined, 'question')).toBe('question')
  })

  it('counts by a key that every object inherits', () => {
    const counts: Record<string, number> = {}
    for (const kind of ['constructor', 'constructor']) counts[kind] = ownValue(counts, kind, 0) + 1
    expect(counts.constructor).toBe(2)
  })

  it('counts by __proto__ too in a table without a prototype', () => {
    const counts: Record<string, number> = Object.create(null)
    for (const kind of ['__proto__', '__proto__']) counts[kind] = ownValue(counts, kind, 0) + 1
    expect(Object.entries(counts)).toEqual([['__proto__', 2]])
  })

  it('is read again when a reactive table gets the key later', () => {
    // fails if only the own-key check runs: that one is not tracked
    const table = reactive<Record<string, string>>({})
    const shown = computed(() => ownValue(table, 'late', 'question'))
    expect(shown.value).toBe('question')
    table.late = 'check'
    expect(shown.value).toBe('check')
  })
})
