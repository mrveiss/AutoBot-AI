// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #22008: the SLM settings offer the three layout densities; the choice takes effect at once and is
 * still there after a reload. That it resizes the kit's table rows and cards is pinned in the kit, with
 * this app's stylesheets (Density.render.test.ts).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import { useSlmDensity } from '@/composables/useSlmDensity'
import GeneralSettings from './GeneralSettings.vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const root = document.documentElement
let wrapper: VueWrapper | undefined

function answer(url: string): unknown {
  return url.endsWith('/api/settings') ? [] : { timezone: 'UTC', ntp_servers: [] }
}

async function density(): Promise<HTMLSelectElement> {
  wrapper = mount(GeneralSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper.get('#slm-density').element as HTMLSelectElement
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  root.removeAttribute('data-layout-density')
  useSlmDensity().init()
  vi.stubGlobal('fetch', vi.fn(async (input: unknown) =>
    new Response(JSON.stringify(answer(String(input))), { status: 200, headers: { 'content-type': 'application/json' } }),
  ))
})

afterEach(() => {
  wrapper?.unmount()
  vi.unstubAllGlobals()
})

describe('the layout density setting', () => {
  it('offers compact, comfortable and spacious, and starts comfortable', async () => {
    const select = await density()
    expect([...select.options].map((o) => [o.value, o.text])).toEqual([
      ['compact', 'Compact'], ['comfortable', 'Comfortable'], ['spacious', 'Spacious'],
    ])
    expect(select.value).toBe('comfortable')
    expect(root.getAttribute('data-layout-density')).toBe('comfortable')
    expect(wrapper!.get('label[for="slm-density"]').text()).toBe('Layout Density')
  })

  it.each(['compact', 'spacious'])('%s takes effect at once and survives a reload', async (choice) => {
    await density()
    await wrapper!.get('#slm-density').setValue(choice)
    expect(root.getAttribute('data-layout-density')).toBe(choice)

    root.removeAttribute('data-layout-density')
    const { init, density: current } = useSlmDensity()
    init()
    expect(current.value).toBe(choice)
    expect(root.getAttribute('data-layout-density')).toBe(choice)
  })
})
