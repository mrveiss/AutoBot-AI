// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The one home of the WCAG 2.x contrast maths used by tests (#21745): the stylesheet
 * specs (vitest) and the rendered contrast check (Playwright, tests/contrast/).
 * Pure: no DOM, no imports.
 */

/** An opaque sRGB colour, 0-255 per channel. */
export type Rgb = readonly [number, number, number]

/** `#RRGGBB` to channels. */
export function hexToRgb(hex: string): Rgb {
  const n = parseInt(hex.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

function channel(value: number): number {
  const c = value / 255
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
}

function luminance([r, g, b]: Rgb): number {
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

/** The WCAG contrast ratio, 1 to 21, of two opaque colours given as channels or `#RRGGBB`. */
export function contrastRatio(a: Rgb | string, b: Rgb | string): number {
  const rgb = (colour: Rgb | string): Rgb => (typeof colour === 'string' ? hexToRgb(colour) : colour)
  const [hi, lo] = [luminance(rgb(a)), luminance(rgb(b))].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

/** WCAG "large scale" text: at least 18pt (24px), or 14pt (18.66px) when bold. */
export function isLargeText(fontSizePx: number, fontWeight: number): boolean {
  return fontSizePx >= 24 || (fontWeight >= 700 && fontSizePx >= (14 * 4) / 3)
}

/** 7 in the two high contrast themes; otherwise AA, 3 for large text and 4.5 for the rest. */
export function requiredRatio(theme: string, fontSizePx: number, fontWeight: number): number {
  if (theme === 'contrast' || theme === 'contrast-dark') return 7
  return isLargeText(fontSizePx, fontWeight) ? 3 : 4.5
}
