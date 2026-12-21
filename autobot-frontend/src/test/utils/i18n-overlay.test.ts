// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22804: the locale overlay replaces an array value whole, never index-wise.
import { describe, expect, it } from 'vitest'
import { effectiveCatalogue, overlay } from './i18n-overlay'

describe('i18n overlay arrays (#22804)', () => {
  it('a locale array replaces the English array whole', () => {
    const merged = overlay({ steps: ['a', 'b', 'c'] }, { steps: ['x'] }) as { steps: unknown }
    expect(Array.isArray(merged.steps)).toBe(true)
    expect(merged.steps).toEqual(['x'])
  })

  it('an array only English has is kept as an array', () => {
    const merged = effectiveCatalogue({ steps: ['a', 'b'], t: 'en' }, { t: 'lv' })
    expect(Array.isArray(merged.steps)).toBe(true)
    expect(merged).toEqual({ steps: ['a', 'b'], t: 'lv' })
  })

  it('a locale array over an English object wins whole', () => {
    expect(overlay({ k: { a: 1 } }, { k: ['x'] })).toEqual({ k: ['x'] })
  })

  it('plain objects still merge key by key', () => {
    expect(overlay({ a: { b: 'en', c: 'en' } }, { a: { b: 'lv' } })).toEqual({ a: { b: 'lv', c: 'en' } })
  })
})
