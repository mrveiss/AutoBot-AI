// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #24014: what script code reads from the tokens follows the theme, in a notation the drawing libraries know.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, nextTick } from 'vue'
import { getCssVar } from '../useCssVars'

const root = document.documentElement

afterEach(() => {
  root.removeAttribute('style')
  root.removeAttribute('data-theme')
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

/** A mutation observer reports after the running task; the computed is read after that. */
async function themeSwitched(): Promise<void> {
  await new Promise((done) => setTimeout(done))
  await nextTick()
}

describe('getCssVar', () => {
  it('is read again when the theme changes', async () => {
    const style = document.createElement('style')
    style.textContent = ":root { --probe: #111111 } :root[data-theme='dark'] { --probe: #eeeeee }"
    document.head.append(style)
    const colour = computed(() => getCssVar('--probe'))
    expect(colour.value).toBe('#111111')

    root.setAttribute('data-theme', 'dark')
    await themeSwitched()
    expect(colour.value).toBe('#eeeeee')
    style.remove()
  })

  it('gives an oklch colour as hex, and a see-through one as rgba', () => {
    vi.stubGlobal('CSS', { supports: (_property: string, value: string) => value in pixels })
    let filled = ''
    const pixels: Record<string, number[]> = {
      'oklch(72% 0.19 149)': [34, 197, 94, 255],
      'oklch(60% 0.2 292 / 0.2)': [139, 92, 246, 51],
    }
    const pixel = {
      set fillStyle(value: string) {
        filled = value
      },
      fillRect: () => undefined,
      getImageData: () => ({ data: pixels[filled] }),
    }
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() => pixel) as never)
    root.style.setProperty('--probe', 'oklch(72% 0.19 149)')
    expect(getCssVar('--probe')).toBe('#22c55e')
    root.style.setProperty('--probe', 'oklch(60% 0.2 292 / 0.2)')
    expect(getCssVar('--probe')).toBe('rgba(139, 92, 246, 0.20)')
    root.style.setProperty('--probe', 'oklch(broken)')
    expect(getCssVar('--probe', '#123456')).toBe('#123456')
  })

  it('leaves everything else as it is, and falls back when there is nothing', () => {
    root.style.setProperty('--probe', '0.75rem')
    expect(getCssVar('--probe')).toBe('0.75rem')
    expect(getCssVar('--not-there', '#123456')).toBe('#123456')
  })
})
