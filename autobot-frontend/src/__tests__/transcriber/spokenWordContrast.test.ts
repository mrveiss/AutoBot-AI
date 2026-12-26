// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The spoken word stands out from its row and can be read, in every theme (#22861). jsdom computes no custom
 * properties, so the classes the component renders are resolved against the stylesheets read as text.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref } from 'vue'
import SegmentWords from '@/components/transcriber/SegmentWords.vue'

const css = (file: string): string =>
  readFileSync(resolve(__dirname, '../../assets/css', file), 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '')

/** The first `name: value;` of *text*, following one `var()` within *scope*. */
function value(text: string, name: string, scope = text): string {
  const found = new RegExp(`${name}:\\s*([^;]+);`).exec(text)?.[1].trim()
  if (!found) throw new Error(`${name} is not declared`)
  const referred = /^var\((--[\w-]+)\)$/.exec(found)?.[1]
  return referred ? value(scope, referred) : found
}

// The five built-in themes: refined-map.css gives each name the theme's own Refined colour.
const bridge = css('themes/refined-map.css')
const themeName = (name: string) => new RegExp(`${name}:\\s*var\\((--[\\w-]+)\\);`).exec(bridge)![1]
const refined = (file: string) => (name: string) => value(css(file), themeName(name))

// The ember variant declares the names itself.
const ember = css('themes/ember.css')
const emberBlock = (mode: string) => {
  const from = ember.indexOf(`[data-theme-variant="ember"][data-theme="${mode}"] {`)
  const block = ember.slice(from, ember.indexOf('}', from))
  return (name: string) => value(block, name, ember)
}

const THEMES: [string, (name: string) => string][] = [
  ['light', refined('design-tokens.css')],
  ['dark', refined('themes/dark.css')],
  ['contrast', refined('themes/contrast.css')],
  ['contrast-dark', refined('themes/contrast-dark.css')],
  ['mono', refined('themes/mono.css')],
  ['ember light', emberBlock('light')],
  ['ember dark', emberBlock('dark')],
]

function ratio(a: string, b: string): number {
  const luminance = (hex: string) => {
    const [r, g, bl] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    const linear = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(bl)
  }
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (high + 0.05) / (low + 0.05)
}

// `bg-autobot-x` and `text-autobot-x` paint `--x` (assets/tailwind.css).
const spoken = mount(SegmentWords, {
  props: { words: [{ text: 'one', start: 0, end: 1 }], active: true, playback: { time: ref(0.5) } },
}).find('.segment-word-active')
const token = (utility: string) => {
  const name = spoken.classes().find((c) => c.startsWith(`${utility}-autobot-`))
  return name ? `--${name.slice(`${utility}-autobot-`.length)}` : undefined
}
// The words only light up in the active row (SegmentRow.vue: bg-autobot-bg-tertiary).
const ROW = '--bg-tertiary'

describe('the spoken word', () => {
  it('names both its fill and its text colour', () => {
    expect(token('bg')).toBeDefined()
    expect(token('text')).toBeDefined()
  })

  it.each(THEMES)('stands out from the row and reads in the %s theme', (_theme, colour) => {
    const fill = colour(token('bg')!)
    expect(ratio(fill, colour(ROW))).toBeGreaterThanOrEqual(3)
    expect(ratio(colour(token('text')!), fill)).toBeGreaterThanOrEqual(4.5)
  })
})
