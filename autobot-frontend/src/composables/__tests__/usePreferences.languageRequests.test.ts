// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Overlapping and failing language loads through usePreferences() (#24230): only the
 * newest request applies and stores, and a file that will not load is never stored.
 */
import { describe, it, expect, beforeAll, beforeEach, afterAll, vi } from 'vitest'
import { nextTick } from 'vue'
import { flushPromises } from '@vue/test-utils'
import { failLoad, finishLoad, loads, resetLoads } from './heldLocaleFiles'
import { COLD_IMPORT_MS, htmlAttr, restoreBrowserLanguages, setBrowserLanguages, visit } from './preferencesVisit'

const apiPut = vi.fn()

vi.mock('@/i18n/localeFiles', () => import('./heldLocaleFiles'))
vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: () => Promise.resolve({ data: { id: 'profile' } }),
    put: (...args: unknown[]) => apiPut(...args),
    patch: () => Promise.resolve({}),
  },
}))
vi.mock('../useThemeRegistry', () => ({ fetchInstalledThemes: () => Promise.resolve([]) }))

const storedKey = () => localStorage.getItem('autobot-language')
const savedPreferences = () => JSON.parse(localStorage.getItem('autobot-preferences') ?? '{}')
const toldProfile = () => apiPut.mock.calls.map((call) => (call[1] as { language_code: string }).language_code)

/** The language held by the composable, the page, both stores and the profile. */
function expectChoice(code: string, language: string): void {
  expect(language).toBe(code)
  expect(htmlAttr('lang')).toBe(code)
  expect(storedKey()).toBe(code)
  expect(savedPreferences().language).toBe(code)
  expect(toldProfile()).toEqual([code])
}

beforeAll(async () => {
  await import('../usePreferences')
}, COLD_IMPORT_MS)

beforeEach(() => {
  localStorage.clear()
  resetLoads()
  apiPut.mockResolvedValue({})
  setBrowserLanguages('en')
})

afterAll(restoreBrowserLanguages)

describe('overlapping requests', () => {
  it('a reset made while a chosen language loads stays the last word', async () => {
    const { prefs } = await visit()
    loads.held.add('de')
    const choice = prefs.setLanguage('de')
    prefs.resetPreferences()
    await flushPromises()
    finishLoad('de')

    await expect(choice).resolves.toBe(false)
    expect(prefs.language.value).toBe('en')
    expect(htmlAttr('lang')).toBe('en')
    expect(storedKey()).toBeNull()
    expect(savedPreferences()).not.toHaveProperty('language')
    expect(toldProfile()).toEqual([])
  })

  it.each([
    ['the newer loads first', ['fr', 'de']],
    ['the older loads first', ['de', 'fr']],
  ])('the newer of two choices wins when %s', async (_name, order) => {
    const { prefs } = await visit()
    loads.held.add('de').add('fr')
    const older = prefs.setLanguage('de')
    const newer = prefs.setLanguage('fr')
    for (const code of order) {
      finishLoad(code)
      await flushPromises()
    }

    await expect(older).resolves.toBe(false)
    await expect(newer).resolves.toBe(true)
    expectChoice('fr', prefs.language.value)
  })

  it('an overtaken choice whose file fails is not an error', async () => {
    const { prefs } = await visit()
    loads.held.add('de')
    const older = prefs.setLanguage('de')
    await prefs.setLanguage('fr')
    failLoad('de')

    await expect(older).resolves.toBe(false)
    await flushPromises()
    expectChoice('fr', prefs.language.value)
  })

  it('a failed choice does not lose the saved language still loading at start-up', async () => {
    localStorage.setItem('autobot-preferences', JSON.stringify({ language: 'de' }))
    loads.held.add('de')
    const { prefs } = await visit()
    loads.broken.add('fr')
    await expect(prefs.setLanguage('fr')).rejects.toThrow()
    finishLoad('de')
    await flushPromises()

    expect(prefs.language.value).toBe('de')
    expect(htmlAttr('lang')).toBe('de')
    expect(storedKey()).toBe('de')
  })
})

describe('a file that cannot be loaded', () => {
  it('is neither shown, stored nor sent to the profile, and is tried again later', async () => {
    const { i18n, prefs } = await visit()
    loads.broken.add('de')
    await expect(prefs.setLanguage('de')).rejects.toThrow()
    await flushPromises()

    expect(prefs.language.value).toBe('en')
    expect(i18n.activeLocale()).toBe('en')
    expect(storedKey()).toBeNull()
    expect(savedPreferences()).not.toHaveProperty('language')
    expect(toldProfile()).toEqual([])

    loads.broken.delete('de')
    await expect(prefs.setLanguage('de')).resolves.toBe(true)
    await flushPromises()
    expectChoice('de', prefs.language.value)
  })

  it('at start-up gives English and leaves the stored choice alone', async () => {
    localStorage.setItem('autobot-language', 'de')
    localStorage.setItem('autobot-preferences', JSON.stringify({ language: 'de' }))
    loads.broken.add('de')
    const { i18n, prefs } = await visit()

    expect(prefs.language.value).toBe('en')
    expect(i18n.activeLocale()).toBe('en')
    expect(htmlAttr('lang')).toBe('en')

    prefs.setFontSize('large')
    await nextTick()
    expect(savedPreferences()).toMatchObject({ fontSize: 'large', language: 'de' })
    expect(storedKey()).toBe('de')
  })

  it('of the browser language at first visit gives English and stores nothing', async () => {
    setBrowserLanguages('ar')
    loads.broken.add('ar')
    const { i18n, prefs } = await visit()

    expect(prefs.language.value).toBe('en')
    expect(i18n.activeLocale()).toBe('en')
    expect(htmlAttr('dir')).toBe('ltr')
    expect(storedKey()).toBeNull()
  })
})
