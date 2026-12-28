// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #13422: a risk tier is readable in every theme of both apps. The token names are read from RiskBadge's own
// styles, the colours from the real stylesheets (the oklch ones browsers use), and the tint from BaseBadge's
// styles, so nothing here restates a name or a value.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import RiskBadge from '../RiskBadge.vue'
import BADGE_SOURCE from '../BaseBadge.vue?raw'
import RISK_SOURCE from '../RiskBadge.vue?raw'
import { RISK_TIERS } from '../../types/riskTier'
import { tokenResolver, type App, type RootAttributes } from './tokenResolve'

const THEMES: [App, string, RootAttributes][] = [
  ...['light', 'dark', 'contrast', 'contrast-dark', 'mono'].map(
    (theme): [App, string, RootAttributes] => ['main', theme, { 'data-theme': theme }],
  ),
  ...['light', 'dark'].map(
    (theme): [App, string, RootAttributes] => ['main', `ember ${theme}`, { 'data-theme': theme, 'data-theme-variant': 'ember' }],
  ),
  ...['light', 'dark', 'contrast', 'mono'].map(
    (theme): [App, string, RootAttributes] => ['slm', theme, { 'data-theme': theme }],
  ),
]

/** What a badge can sit on: a card, a raised or hovered row, a well. */
const SURFACES = ['--aui-color-surface', '--aui-color-surface-raised', '--aui-color-surface-sunken']

type Rgb = number[]

function hex(colour: string): Rgb {
  const digits = colour.match(/^#([\da-f]{3}|[\da-f]{6})$/i)?.[1]
  if (!digits) throw new Error(`not a plain colour: ${colour}`)
  const full = digits.length === 3 ? [...digits].map((c) => c + c).join('') : digits
  return [0, 2, 4].map((at) => parseInt(full.slice(at, at + 2), 16))
}

/** `oklch(L% C H)` as sRGB channels, clipped to the gamut (CSS Color 4 conversion through OKLab). */
function oklch(value: string): Rgb {
  const parts = value.match(/^oklch\(\s*([\d.]+)(%?)\s+([\d.]+)\s+([\d.]+)\s*\)$/)
  if (!parts) throw new Error(`not an opaque oklch colour: ${value}`)
  const lightness = Number(parts[1]) / (parts[2] ? 100 : 1)
  const [chroma, hue] = [Number(parts[3]), (Number(parts[4]) * Math.PI) / 180]
  const [a, b] = [chroma * Math.cos(hue), chroma * Math.sin(hue)]
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const q = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * q,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * q,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * q,
  ]
    .map((c) => Math.min(1, Math.max(0, c)))
    .map((c) => 255 * (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055))
}

/** `color-mix(in srgb, A n%, B)`, an oklch colour or a hex one. */
function rgb(value: string): Rgb {
  const mix = value.match(/^color-mix\(in srgb,\s*(.+?)\s+(\d+)%,\s*(.+)\)$/)
  if (mix) return over(rgb(mix[1]), Number(mix[2]) / 100, rgb(mix[3]))
  return value.startsWith('oklch(') ? oklch(value) : hex(value)
}

function over(top: Rgb, share: number, bottom: Rgb): Rgb {
  return top.map((channel, i) => channel * share + bottom[i] * (1 - share))
}

function contrast(a: Rgb, b: Rgb): number {
  const luminance = (colour: Rgb) => {
    const [r, g, blue] = colour.map((c) => c / 255).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * blue
  }
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (light + 0.05) / (dark + 0.05)
}

/** The share of the tier colour behind a subtle badge's label. */
const TINT = Number(BADGE_SOURCE.match(/\.aui-badge--subtle \{\s*background-color: color-mix\(in srgb, var\(--aui-badge-color\) (\d+)%, transparent\)/)?.[1]) / 100

/** The tokens RiskBadge's rule for *tier* paints with: the tint behind the label and the label's ink. */
function tierTokens(tier: string): { fill: string; ink: string } {
  const rule = RISK_SOURCE.match(new RegExp(`\\.aui-badge\\.aui-risk-badge--${tier} \\{([^}]*--aui-badge-color[^}]*)\\}`))?.[1]
  const fill = rule?.match(/--aui-badge-color:\s*var\((--[\w-]+)\)/)?.[1]
  const ink = rule?.match(/(?<![\w-])color:\s*var\((--[\w-]+)\)/)?.[1]
  if (!fill || !ink) throw new Error(`RiskBadge no longer paints the ${tier} tier with tokens`)
  return { fill, ink }
}

describe('RiskBadge label contrast (#13422)', () => {
  it('reads the tint from the badge styles', () => {
    expect(TINT).toBeGreaterThan(0)
  })

  it('reads the oklch values a browser uses', () => {
    expect(tokenResolver('main', {})('--color-primary')).not.toMatch(/^oklch/)
    expect(tokenResolver('main', {}, { oklch: true })('--color-primary')).toMatch(/^oklch/)
  })

  describe.each(THEMES)('%s app, %s', (app, _theme, attributes) => {
    const resolve = tokenResolver(app, attributes, { oklch: true })

    // The label is small text at every badge size, so WCAG asks 4.5:1 of all of them.
    it.each(RISK_TIERS)('%s reads at 4.5:1 on every surface', (tier) => {
      const subtle = mount(RiskBadge, { props: { tier, label: tier } }).classes().includes('aui-badge--subtle')
      const tokens = tierTokens(tier)
      const ink = rgb(resolve(tokens.ink))
      for (const surface of SURFACES) {
        const below = rgb(resolve(surface))
        const behind = subtle ? over(rgb(resolve(tokens.fill)), TINT, below) : below
        expect(contrast(ink, behind), surface).toBeGreaterThanOrEqual(4.5)
      }
    })
  })
})
