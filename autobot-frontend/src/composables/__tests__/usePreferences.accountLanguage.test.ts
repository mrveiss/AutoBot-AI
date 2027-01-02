// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The interface language follows the person, not the installation or the device (#24362).
 * Answers have the shape of GET /users/me/preferences.
 */
import { describe, it, expect, beforeAll, beforeEach, afterAll, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import {
  COLD_IMPORT_MS, LOCALE_LOAD, htmlAttr, restoreBrowserLanguages, setBrowserLanguages, visit,
} from './preferencesVisit'

const apiGet = vi.fn()
const apiPatch = vi.fn()
const apiPut = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  default: {
    call: (method: string, path: string, args?: { body?: unknown }) =>
      method === 'get' ? apiGet(path) : apiPatch(path, args?.body),
    get: (...args: unknown[]) => apiGet(...args),
    put: (...args: unknown[]) => apiPut(...args),
    patch: (...args: unknown[]) => apiPatch(...args),
  },
}))
vi.mock('../useThemeRegistry', () => ({ fetchInstalledThemes: () => Promise.resolve([]) }))

const answer = (ui_language: string | null) => ({
  success: true,
  data: { user_id: 'u', preferences: { ui_language } },
})
const storedKey = () => localStorage.getItem('autobot-language')
const saved = () => apiPatch.mock.calls.map((call) => call[1])

beforeAll(async () => {
  await Promise.all([
    import('../usePreferences'),
    import('@/i18n/locales/en.json'),
    import('@/i18n/locales/de.json'),
    import('@/i18n/locales/fr.json'),
    import('@/i18n/locales/lv.json'),
  ])
}, COLD_IMPORT_MS)

beforeEach(() => {
  localStorage.clear()
  apiGet.mockReset()
  apiPatch.mockReset()
  apiPut.mockReset()
  apiPatch.mockResolvedValue({})
  setBrowserLanguages('fr')
})

afterAll(restoreBrowserLanguages)

async function signIn(account: string, freshSignIn = true) {
  const page = await visit()
  await page.prefs.loadLanguageFromAccount(account, { freshSignIn })
  await flushPromises()
  return page
}

describe('after sign-in on another device', () => {
  it('shows the language the person chose', async () => {
    apiGet.mockResolvedValue(answer('lv'))
    const { prefs } = await signIn('ann')

    expect(prefs.language.value).toBe('lv')
    expect(htmlAttr('lang')).toBe('lv')
    expect(apiGet.mock.calls[0][0]).toMatch(/\/users\/me\/preferences$/)
  })

  it.each([[null], ['xx']])('keeps the browser language for %s and uploads nothing', async (value) => {
    apiGet.mockResolvedValue(answer(value))
    const { prefs } = await signIn('ann')

    expect(prefs.language.value).toBe('fr')
    expect(storedKey()).toBeNull()
    expect(saved()).toEqual([])
  })
})

describe('saving a choice', () => {
  it('goes to the person\'s preferences and never to the personality profile', async () => {
    apiGet.mockResolvedValue(answer(null))
    const { prefs } = await signIn('ann')
    await prefs.setLanguage('de')
    await flushPromises()

    expect(saved()).toEqual([{ ui_language: 'de' }])
    expect(apiPut).not.toHaveBeenCalled()
    expect(apiGet.mock.calls.filter((call) => String(call[0]).includes('personality'))).toEqual([])
  })

  it('is forgotten on the account by a reset', async () => {
    apiGet.mockResolvedValue(answer('de'))
    const { prefs } = await signIn('ann')
    prefs.resetPreferences()
    await flushPromises()

    expect(saved()).toContainEqual({ ui_language: null })
    expect(prefs.language.value).toBe('fr')
  })
})

describe('saves that overlap', () => {
  it('are sent one after the other, so the account ends with the last one', async () => {
    apiGet.mockResolvedValue(answer(null))
    const { prefs } = await signIn('ann')
    let finish: (value: unknown) => void = () => {}
    apiPatch.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))

    await prefs.setLanguage('de')
    prefs.resetPreferences()
    await flushPromises()
    expect(saved()).toEqual([{ ui_language: 'de' }])

    finish({})
    await flushPromises()
    expect(saved()).toEqual([{ ui_language: 'de' }, { ui_language: null }])
  })
})

describe('a reset made on another device', () => {
  it('drops a language this device took from the account, at the next sign-in', async () => {
    apiGet.mockResolvedValue(answer('de'))
    await signIn('ann')
    apiGet.mockResolvedValue(answer(null))
    const { prefs } = await signIn('ann')

    expect(prefs.language.value).toBe('fr')
    expect(storedKey()).toBeNull()
    expect(saved()).toEqual([])
  })

  it.each([
    ['drops a language this device saved to the account', true, 'fr'],
    ['keeps a language that never reached the account', false, 'de'],
  ])('%s', async (_name, saves, expected) => {
    apiGet.mockResolvedValue(answer(null))
    const first = await signIn('ann')
    if (!saves) apiPatch.mockRejectedValue(new Error('down'))
    await first.prefs.setLanguage('de')
    await flushPromises()
    const { prefs } = await signIn('ann')

    expect(prefs.language.value).toBe(expected)
  })
})

describe('another person in the same browser', () => {
  it.each([
    ['who never chose', () => Promise.resolve(answer(null))],
    ['whose account cannot be read', () => Promise.reject(new Error('down'))],
  ])('does not get the earlier language: someone %s', async (_name, read) => {
    apiGet.mockResolvedValue(answer('de'))
    await signIn('ann')
    apiGet.mockImplementation(read)
    const { prefs } = await signIn('bob')

    expect(prefs.language.value).toBe('fr')
    await vi.waitFor(() => expect(htmlAttr('lang')).toBe('fr'), LOCALE_LOAD)
    expect(storedKey()).toBeNull()
    expect(saved()).toEqual([])
  })

  it('does not get a choice made before accounts kept it, once its person was seen', async () => {
    localStorage.setItem('autobot-language', 'de')
    apiGet.mockResolvedValue(answer(null))
    expect((await signIn('ann', false)).prefs.language.value).toBe('de')
    expect((await signIn('bob')).prefs.language.value).toBe('fr')
    expect(saved()).toEqual([])
  })
})

describe('a tab left open while another one signs a second person in', () => {
  it('does not write the first person\'s language back, by a save or by a choice', async () => {
    apiGet.mockResolvedValue(answer('de'))
    const { prefs } = await signIn('ann')
    // The other tab, signing bob in, writes the shared storage.
    localStorage.setItem('autobot-language-owner', 'bob')
    localStorage.setItem('autobot-language', 'lv')
    localStorage.setItem('autobot-preferences', JSON.stringify({ language: 'lv' }))

    prefs.setFontSize('large')
    await flushPromises()
    const preferences = () => JSON.parse(localStorage.getItem('autobot-preferences') ?? '{}')
    expect(preferences()).toMatchObject({ fontSize: 'large', language: 'lv' })

    await prefs.setLanguage('fr')
    await flushPromises()
    expect(preferences().language).toBe('lv')
    expect(storedKey()).toBe('lv')
    expect(localStorage.getItem('autobot-language-owner')).toBe('bob')
    expect(saved()).not.toContainEqual({ ui_language: 'fr' })
  })
})

describe('a slow or failed read', () => {
  it('does not undo a choice made while it was under way', async () => {
    let finish: (value: unknown) => void = () => {}
    apiGet.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    const { prefs } = await visit()
    const read = prefs.loadLanguageFromAccount('ann', { freshSignIn: true })
    await prefs.setLanguage('lv')
    finish(answer('de'))
    await read

    expect(prefs.language.value).toBe('lv')
    expect(saved()).toEqual([{ ui_language: 'lv' }])
  })

  it('leaves this person\'s device language alone when it fails', async () => {
    apiGet.mockResolvedValue(answer('de'))
    await signIn('ann')
    apiGet.mockRejectedValue(new Error('down'))
    const { prefs } = await signIn('ann')

    expect(prefs.language.value).toBe('de')
  })

  it('is not made on a session restore of the same person', async () => {
    apiGet.mockResolvedValue(answer('de'))
    await signIn('ann')
    apiGet.mockClear()
    const { prefs } = await signIn('ann', false)

    expect(apiGet).not.toHaveBeenCalled()
    expect(prefs.language.value).toBe('de')
  })
})
