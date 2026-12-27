// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #21933: a word from the server or from storage that every object inherits is not a known key.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { stateText } from '../systemStatusServices'

describe('system status words', () => {
  it('translates a known state and shows an inherited name as sent', () => {
    expect(stateText('running')).toHaveProperty('key')
    expect(stateText('constructor')).toEqual({ raw: 'constructor' })
  })
})

describe('the stored theme preset', () => {
  beforeEach(() => {
    localStorage.clear()
    document.documentElement.removeAttribute('data-theme')
    vi.resetModules()
  })

  it.each(['constructor', 'toString'])('ignores a stored %s and applies the default theme', async (stored) => {
    localStorage.setItem('autobot-theme-preset', stored)
    const { EFFECTIVE_THEMES, initializeTheme } = await import('../useTheme')

    initializeTheme()

    expect(EFFECTIVE_THEMES).toContain(document.documentElement.getAttribute('data-theme'))
  })
})
