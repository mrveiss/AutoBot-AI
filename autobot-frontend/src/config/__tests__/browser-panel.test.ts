// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect } from 'vitest'
import { BROWSER_DEFAULT_URL, BROWSER_VIEWPORT_WIDTH, BROWSER_VIEWPORT_HEIGHT } from '../browser-panel'

describe('browser panel defaults (#22150)', () => {
  it('are a browsable http(s) URL and a positive viewport', () => {
    expect(BROWSER_DEFAULT_URL).toMatch(/^https?:\/\//)
    expect(BROWSER_VIEWPORT_WIDTH).toBeGreaterThan(0)
    expect(BROWSER_VIEWPORT_HEIGHT).toBeGreaterThan(0)
  })
})
