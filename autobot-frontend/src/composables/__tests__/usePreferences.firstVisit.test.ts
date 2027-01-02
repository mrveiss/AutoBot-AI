// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Starting language through usePreferences() with the real i18n module (#24230):
 * the browser's language holds on a first visit, a stored one wins, and nothing is
 * stored for a visitor who chose nothing.
 */
import { describe, it, expect, beforeAll, beforeEach, afterAll, vi } from 'vitest'
import { nextTick } from 'vue'
import { flushPromises } from '@vue/test-utils'
import {
  COLD_IMPORT_MS, LOCALE_LOAD, htmlAttr, restoreBrowserLanguages, setBrowserLanguages, visit,
} from './preferencesVisit'

const apiGet = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: (...args: unknown[]) => apiGet(...args),
    put: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
  },
}))
vi.mock('../useThemeRegistry', () => ({ fetchInstalledThemes: () => Promise.resolve([]) }))

const storedKey = () => localStorage.getItem('autobot-language')
const savedPreferences = () => JSON.parse(localStorage.getItem('autobot-preferences') ?? '{}')

beforeAll(async () => {
  await Promise.all([
    import('../usePreferences'),
    import('@/i18n/locales/en.json'),
    import('@/i18n/locales/ar.json'),
    import('@/i18n/locales/de.json'),
    import('@/i18n/locales/fr.json'),
  ])
}, COLD_IMPORT_MS)

beforeEach(() => {
  localStorage.clear()
  apiGet.mockResolvedValue({})
})

afterAll(restoreBrowserLanguages)

describe('first visit: the browser language', () => {
  it('stays, right to left, after usePreferences() has run, and is not stored', async () => {
    setBrowserLanguages('ar')
    const { i18n, prefs } = await visit()

    expect(prefs.language.value).toBe('ar')
    expect(i18n.activeLocale()).toBe('ar')
    expect(htmlAttr('lang')).toBe('ar')
    expect(htmlAttr('dir')).toBe('rtl')
    expect(storedKey()).toBeNull()
  })

  it('is not stored by changing another preference, so a later browser change counts', async () => {
    setBrowserLanguages('ar')
    const { prefs } = await visit()
    prefs.setFontSize('large')
    await nextTick()

    expect(savedPreferences().fontSize).toBe('large')
    expect(savedPreferences()).not.toHaveProperty('language')

    setBrowserLanguages('de')
    expect((await visit()).prefs.language.value).toBe('de')
  })

  it('resolves a regional code to the language that has texts', async () => {
    setBrowserLanguages('de-AT')
    const { prefs } = await visit()

    expect(prefs.language.value).toBe('de')
    expect(htmlAttr('lang')).toBe('de')
  })
})

describe('a stored language', () => {
  it('wins over the browser language and stays stored', async () => {
    localStorage.setItem('autobot-language', 'de')
    setBrowserLanguages('ar')
    const { i18n, prefs } = await visit()

    expect(prefs.language.value).toBe('de')
    expect(i18n.activeLocale()).toBe('de')
    expect(htmlAttr('dir')).toBe('ltr')
    expect(storedKey()).toBe('de')
  })

  it('from the saved preferences wins over the browser language', async () => {
    localStorage.setItem('autobot-preferences', JSON.stringify({ language: 'de' }))
    setBrowserLanguages('ar')
    const { prefs } = await visit()

    await vi.waitFor(() => expect(htmlAttr('lang')).toBe('de'), LOCALE_LOAD)
    expect(prefs.language.value).toBe('de')
    expect(storedKey()).toBe('de')
  })

  it('from the saved preferences wins over a different one under the stored key', async () => {
    localStorage.setItem('autobot-preferences', JSON.stringify({ language: 'fr' }))
    localStorage.setItem('autobot-language', 'de')
    setBrowserLanguages('ar')
    const { prefs } = await visit()

    await vi.waitFor(() => expect(htmlAttr('lang')).toBe('fr'), LOCALE_LOAD)
    expect(prefs.language.value).toBe('fr')
    expect(storedKey()).toBe('fr')
  })
})

describe('a stored value the app has no texts for', () => {
  it('is passed over for the browser language and left as it is', async () => {
    localStorage.setItem('autobot-language', 'xx')
    setBrowserLanguages('ar')
    const { i18n, prefs } = await visit()

    expect(prefs.language.value).toBe('ar')
    expect(i18n.activeLocale()).toBe('ar')
    expect(storedKey()).toBe('xx')
  })

  it('in the saved preferences gives way to a valid stored one and stays saved', async () => {
    localStorage.setItem('autobot-preferences', JSON.stringify({ language: 'xx' }))
    localStorage.setItem('autobot-language', 'de')
    setBrowserLanguages('ar')
    const { prefs } = await visit()

    expect(prefs.language.value).toBe('de')
    expect(htmlAttr('lang')).toBe('de')
    expect(storedKey()).toBe('de')

    prefs.setFontSize('large')
    await nextTick()
    expect(savedPreferences()).toMatchObject({ fontSize: 'large', language: 'xx' })
  })

  it('in the saved preferences alone survives a change of another preference', async () => {
    localStorage.setItem('autobot-preferences', JSON.stringify({ language: 'xx' }))
    setBrowserLanguages('ar')
    const { prefs } = await visit()
    prefs.setFontSize('large')
    await nextTick()

    expect(prefs.language.value).toBe('ar')
    expect(savedPreferences()).toMatchObject({ fontSize: 'large', language: 'xx' })
    expect(storedKey()).toBeNull()
  })
})

describe('a browser language without texts', () => {
  it('gives English without storing it', async () => {
    setBrowserLanguages('xx-XX')
    const { i18n, prefs } = await visit()

    expect(prefs.language.value).toBe('en')
    expect(i18n.activeLocale()).toBe('en')
    expect(storedKey()).toBeNull()

    setBrowserLanguages('ar')
    expect((await visit()).prefs.language.value).toBe('ar')
  })
})

describe('resetPreferences()', () => {
  it('returns to the browser language and forgets the chosen one', async () => {
    setBrowserLanguages('ar')
    const { prefs } = await visit()
    await prefs.setLanguage('de')
    expect(storedKey()).toBe('de')

    prefs.resetPreferences()
    await flushPromises()

    expect(prefs.language.value).toBe('ar')
    expect(htmlAttr('dir')).toBe('rtl')
    expect(storedKey()).toBeNull()
    expect(savedPreferences()).not.toHaveProperty('language')
  })
})
