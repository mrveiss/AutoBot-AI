// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** The language control on a first visit, on a failed load and on an overtaken one (#24230). */
import { describe, it, expect, beforeAll, beforeEach, afterAll, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { finishLoad, loads, resetLoads } from '@/composables/__tests__/heldLocaleFiles'
import {
  COLD_IMPORT_MS, restoreBrowserLanguages, setBrowserLanguages, visit,
} from '@/composables/__tests__/preferencesVisit'

const showToast = vi.fn()

vi.mock('@/i18n/localeFiles', () => import('@/composables/__tests__/heldLocaleFiles'))
vi.mock('@/composables/useNotificationBus', () => ({
  useNotificationBus: () => ({ showToast: (...args: unknown[]) => showToast(...args) }),
}))
vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: () => Promise.resolve({}),
    put: () => Promise.resolve({}),
    patch: () => Promise.resolve({}),
  },
}))
vi.mock('@/composables/useThemeRegistry', () => ({ fetchInstalledThemes: () => Promise.resolve([]) }))

async function openPanel() {
  const { i18n, prefs } = await visit()
  const Panel = (await import('../LanguageSettingsPanel.vue')).default
  const wrapper = mount(Panel, { global: { plugins: [i18n.default] } })
  const select = wrapper.find('select')
  return { prefs, select, shown: () => (select.element as HTMLSelectElement).value }
}

const toastKinds = () => showToast.mock.calls.map((call) => call[1])

beforeAll(async () => {
  await Promise.all([import('@/composables/usePreferences'), import('../LanguageSettingsPanel.vue')])
}, COLD_IMPORT_MS)

beforeEach(() => {
  localStorage.clear()
  resetLoads()
  setBrowserLanguages('de')
})

afterAll(restoreBrowserLanguages)

describe('LanguageSettingsPanel', () => {
  it('lets a first visitor store the detected language as their choice', async () => {
    const { select, shown } = await openPanel()
    // Not the language's own value, or picking it would fire no change in a browser.
    expect(shown()).toBe('')
    expect(select.find('option[value=""]').text()).toBe(select.find('option[value="de"]').text())

    await select.setValue('de')
    await flushPromises()

    expect(localStorage.getItem('autobot-language')).toBe('de')
    expect(shown()).toBe('de')
    expect(select.find('option[value=""]').exists()).toBe(false)
  })

  it('reports a failed load and goes back to the language shown', async () => {
    localStorage.setItem('autobot-language', 'de')
    const { select, shown } = await openPanel()
    loads.broken.add('fr')

    await select.setValue('fr')
    await flushPromises()

    expect(toastKinds()).toEqual(['error'])
    expect(shown()).toBe('de')
  })

  it('goes back to the language shown when a reset overtakes a choice', async () => {
    const { prefs, select, shown } = await openPanel()
    loads.held.add('fr')

    await select.setValue('fr')
    prefs.resetPreferences()
    await flushPromises()
    finishLoad('fr')
    await flushPromises()

    expect(prefs.language.value).toBe('de')
    expect(shown()).toBe('')
    expect(toastKinds()).toEqual([])
  })

  it('keeps a newer choice that is still loading when the older one finishes', async () => {
    const { select, shown } = await openPanel()
    loads.held.add('fr').add('es')

    await select.setValue('fr')
    await select.setValue('es')
    finishLoad('fr')
    await flushPromises()
    expect(shown()).toBe('es')

    finishLoad('es')
    await flushPromises()
    expect(shown()).toBe('es')
    expect(localStorage.getItem('autobot-language')).toBe('es')
    expect(toastKinds()).toEqual(['success'])
  })

  it('reports nothing for a choice that a newer one overtook', async () => {
    const { prefs, select, shown } = await openPanel()
    loads.held.add('fr')

    await select.setValue('fr')
    await prefs.setLanguage('ar')
    finishLoad('fr')
    await flushPromises()

    expect(toastKinds()).toEqual([])
    expect(shown()).toBe('ar')
  })
})
