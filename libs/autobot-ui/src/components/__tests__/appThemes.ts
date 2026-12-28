// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Test helper (#14778, #14779): every theme of both apps, and the WCAG contrast of two of their colours.
import type { App, RootAttributes } from './tokenResolve'

export interface AppTheme {
  app: App
  theme: string
  attributes: RootAttributes
}

export const APP_THEMES: AppTheme[] = [
  ...['light', 'dark', 'contrast', 'contrast-dark', 'mono'].map((theme) => ({ app: 'main' as const, theme })),
  ...['light', 'dark', 'contrast', 'mono'].map((theme) => ({ app: 'slm' as const, theme })),
]
  .map((one) => ({ ...one, attributes: { 'data-theme': one.theme } as RootAttributes }))
  .concat(
    ['light', 'dark'].map((theme) => ({
      app: 'main' as const,
      theme: `ember ${theme}`,
      attributes: { 'data-theme': theme, 'data-theme-variant': 'ember' },
    })),
  )

function channels(colour: string): number[] {
  const hex = colour.match(/^#([\da-f]{3}|[\da-f]{6})$/i)?.[1]
  if (!hex) throw new Error(`not a plain colour: ${colour}`)
  const full = hex.length === 3 ? [...hex].map((c) => c + c).join('') : hex
  return [0, 2, 4].map((at) => parseInt(full.slice(at, at + 2), 16) / 255)
}

/** WCAG contrast ratio of two hex colours. */
export function contrast(a: string, b: string): number {
  const luminance = (colour: string) => {
    const [r, g, blue] = channels(colour).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * blue
  }
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (light + 0.05) / (dark + 0.05)
}
