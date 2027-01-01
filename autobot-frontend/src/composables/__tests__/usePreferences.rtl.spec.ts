// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * RTL Startup Tests for usePreferences
 *
 * The stored language must reach html[dir] and html[lang] through the real
 * usePreferences() and the real i18n module (#1510, #24230).
 */
import { describe, it, expect, beforeAll, beforeEach, afterAll, vi } from 'vitest'
import {
  COLD_IMPORT_MS, LOCALE_LOAD, htmlAttr, restoreBrowserLanguages, setBrowserLanguages, visit,
} from './preferencesVisit'

vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: () => Promise.resolve({}),
    put: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
  },
}))
vi.mock('../useThemeRegistry', () => ({ fetchInstalledThemes: () => Promise.resolve([]) }))

/** Load the page with `language` in the saved preferences and wait until it is shown. */
async function visitWithPreference(language: string): Promise<void> {
  localStorage.setItem('autobot-preferences', JSON.stringify({ language }))
  await visit()
  await vi.waitFor(() => expect(htmlAttr('lang')).toBe(language), LOCALE_LOAD)
}

beforeAll(async () => {
  await Promise.all([
    import('../usePreferences'),
    import('@/i18n/locales/en.json'),
    import('@/i18n/locales/ar.json'),
    import('@/i18n/locales/he.json'),
    import('@/i18n/locales/fa.json'),
    import('@/i18n/locales/ur.json'),
    import('@/i18n/locales/de.json'),
  ])
}, COLD_IMPORT_MS)

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('dir')
  document.documentElement.removeAttribute('lang')
  setBrowserLanguages('en')
})

afterAll(restoreBrowserLanguages)

describe('usePreferences startup RTL behavior', () => {
  it.each(['ar', 'he', 'fa', 'ur'])('sets dir=rtl and lang when the stored language is %s', async (language) => {
    await visitWithPreference(language)
    expect(htmlAttr('dir')).toBe('rtl')
  })

  it.each(['en', 'de'])('sets dir=ltr and lang when the stored language is %s', async (language) => {
    await visitWithPreference(language)
    expect(htmlAttr('dir')).toBe('ltr')
  })

  it('reads the autobot-language key when autobot-preferences is absent', async () => {
    localStorage.setItem('autobot-language', 'ar')
    await visit()
    expect(htmlAttr('dir')).toBe('rtl')
    expect(htmlAttr('lang')).toBe('ar')
  })

  it('defaults to ltr when nothing is stored and the browser reads left to right', async () => {
    await visit()
    expect(htmlAttr('dir')).toBe('ltr')
  })

  it('stores the saved-preference language as the choice during initialization', async () => {
    await visitWithPreference('ar')
    expect(localStorage.getItem('autobot-language')).toBe('ar')
  })
})
