// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The shared density names, storage and document application (#22008).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  DEFAULT_LAYOUT_DENSITY, LAYOUT_DENSITIES, PREFERENCES_STORAGE_KEY, applyLayoutDensity,
  normaliseLayoutDensity, readStoredLayoutDensity, writeStoredLayoutDensity,
} from '../layoutDensity'

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-layout-density')
})
afterEach(() => vi.restoreAllMocks())

const stored = () => JSON.parse(localStorage.getItem(PREFERENCES_STORAGE_KEY)!)

describe('layoutDensity', () => {
  it('offers three densities, smallest first, and starts comfortable', () => {
    expect([...LAYOUT_DENSITIES]).toEqual(['compact', 'comfortable', 'spacious'])
    expect(DEFAULT_LAYOUT_DENSITY).toBe('comfortable')
  })

  it.each(LAYOUT_DENSITIES)('%s is stored, read back and put on the page', (density) => {
    expect(writeStoredLayoutDensity(density)).toBe(true)
    expect(stored()).toEqual({ layoutDensity: density })
    expect(readStoredLayoutDensity()).toBe(density)
    applyLayoutDensity(density)
    expect(document.documentElement.getAttribute('data-layout-density')).toBe(density)
  })

  it('leaves the other stored preferences as they are', () => {
    localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify({ fontSize: 'large', layoutDensity: 'compact' }))
    writeStoredLayoutDensity('spacious')
    expect(stored()).toEqual({ fontSize: 'large', layoutDensity: 'spacious' })
  })

  it.each([undefined, null, '', 'dense', 3])('reads %s as comfortable', (value) => {
    expect(normaliseLayoutDensity(value)).toBe('comfortable')
  })

  it.each(['not json', '[]', 'null', '{"layoutDensity":"dense"}'])('a stored %s reads as comfortable', (text) => {
    localStorage.setItem(PREFERENCES_STORAGE_KEY, text)
    expect(readStoredLayoutDensity()).toBe('comfortable')
  })

  it('says so when the browser refuses to store', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('refused')
    })
    expect(writeStoredLayoutDensity('compact')).toBe(false)
  })
})
