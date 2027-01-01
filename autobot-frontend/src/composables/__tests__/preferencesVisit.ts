// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * One page load for the usePreferences() language tests (#24230). The importing test
 * file declares its own vi.mock() calls; they apply to the imports made here too.
 */
import { vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'

/** Budget for the first import, which pays the cold transform of the graph and locales. */
export const COLD_IMPORT_MS = 120_000
/** vi.waitFor options for a locale file loaded after module reset, on a loaded runner. */
export const LOCALE_LOAD = { timeout: 5_000 }

const originalLanguages = Object.getOwnPropertyDescriptor(window.navigator, 'languages')

export function setBrowserLanguages(...languages: string[]): void {
  Object.defineProperty(window.navigator, 'languages', { value: languages, configurable: true })
}

export function restoreBrowserLanguages(): void {
  if (originalLanguages) Object.defineProperty(window.navigator, 'languages', originalLanguages)
  else Reflect.deleteProperty(window.navigator, 'languages')
}

export const htmlAttr = (name: string) => document.documentElement.getAttribute(name)

/** Fresh modules, i18n started as main.ts does, then usePreferences(). */
export async function visit() {
  vi.resetModules()
  const i18n = await import('@/i18n')
  await i18n.initI18n()
  const prefs = (await import('../usePreferences')).usePreferences()
  // Lets a locale change started by usePreferences() land before anything is asserted.
  await flushPromises()
  return { i18n, prefs }
}
