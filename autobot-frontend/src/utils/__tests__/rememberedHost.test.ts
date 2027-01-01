// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** A remembered host is its id and nothing more (#24472). */

import { describe, it, expect, beforeEach } from 'vitest'
import { rememberedHostId } from '../rememberedHost'

const KEY = 'autobot_default_ssh_host'

describe('rememberedHostId', () => {
  beforeEach(() => localStorage.clear())

  it('returns a remembered id as it is', () => {
    localStorage.setItem(KEY, 'h1')
    expect(rememberedHostId(localStorage, KEY)).toBe('h1')
  })

  it('takes the id of an entry with more fields and drops the rest', () => {
    localStorage.setItem(KEY, JSON.stringify({ id: 'h1', host: 'box.example.test', username: 'alice' }))
    expect(rememberedHostId(localStorage, KEY)).toBe('h1')
    expect(localStorage.getItem(KEY)).toBe('h1')
  })

  it.each(['{"host":"box.example.test"}', '{not json'])('uses nothing from an entry without an id: %s', (saved) => {
    localStorage.setItem(KEY, saved)
    expect(rememberedHostId(localStorage, KEY)).toBeNull()
  })

  it('answers null when nothing is remembered', () => {
    expect(rememberedHostId(localStorage, KEY)).toBeNull()
  })
})
