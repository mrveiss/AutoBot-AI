// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, vi, afterEach } from 'vitest'

async function load() {
  vi.resetModules()
  return await import('../browser-panel')
}

describe('browser panel defaults (#22150)', () => {
  afterEach(() => vi.unstubAllEnvs())

  it('offers no start page and a positive viewport when nothing is configured', async () => {
    vi.stubEnv('VITE_BROWSER_DEFAULT_URL', '')
    const panel = await load()
    expect(panel.BROWSER_DEFAULT_URL).toBe('')
    expect(panel.BROWSER_VIEWPORT_WIDTH).toBeGreaterThan(0)
    expect(panel.BROWSER_VIEWPORT_HEIGHT).toBeGreaterThan(0)
  })

  it('offers the configured start page', async () => {
    vi.stubEnv('VITE_BROWSER_DEFAULT_URL', 'https://start.example.test')
    expect((await load()).BROWSER_DEFAULT_URL).toBe('https://start.example.test')
  })
})
