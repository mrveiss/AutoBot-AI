// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #22008: the SLM settings offer the three layout densities; the choice takes effect at once and is
 * still there after a reload. Switching it resizes a mounted kit table and card without touching their
 * props; the sizes of each density are pinned in the kit (Density.tokens.test.ts).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { BaseCard, BaseTable } from '@autobot/ui'
import cardSource from '../../../../libs/autobot-ui/src/components/BaseCard.vue?raw'
import tableSource from '../../../../libs/autobot-ui/src/components/BaseTable.vue?raw'
import { px } from '../../../../libs/autobot-ui/src/components/__tests__/densityResolve'
import { tokenResolver } from '../../../../libs/autobot-ui/src/components/__tests__/tokenResolve'
import en from '@/locales/en.json'
import appEntry from '@/main.ts?raw'
import { useSlmDensity } from '@/composables/useSlmDensity'
import GeneralSettings from './GeneralSettings.vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const root = document.documentElement
let wrapper: VueWrapper | undefined
const unmountKit: Array<() => void> = []

function answer(url: string): unknown {
  return url.endsWith('/api/settings') ? [] : { timezone: 'UTC', ntp_servers: [] }
}

async function density(): Promise<HTMLSelectElement> {
  wrapper = mount(GeneralSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper.get('#slm-density').element as HTMLSelectElement
}

/**
 * Pixels that `prop` of a rendered kit part has now: the token its own style rule names, resolved from this
 * app's stylesheets under the density that <html> carries. jsdom does not resolve custom properties itself.
 */
function sizeNow(part: Element, source: string, slot: string, prop: string): number {
  expect(part.querySelector(`[data-slot="${slot}"]`), slot).not.toBeNull()
  const rule = source.split('<style scoped>')[1].match(new RegExp(`\\n\\[data-slot="${slot}"\\] \\{([^}]*)\\}`))![1]
  const token = rule.match(new RegExp(`\\n\\s*${prop}: var\\((--[\\w-]+)\\);`))![1]
  return px(tokenResolver('slm', { 'data-layout-density': root.getAttribute('data-layout-density')! })(token))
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
  unmountKit.splice(0).forEach((unmount) => unmount())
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

  it('switching it resizes a mounted kit table and card, whose props stay the same', async () => {
    const table = mount(BaseTable, { props: { columns: [{ key: 'a', label: 'A' }], rows: [{ id: 1, a: 1 }] } })
    const card = mount(BaseCard, { props: { title: 'T' }, slots: { default: 'x' } })
    unmountKit.push(() => table.unmount(), () => card.unmount())
    const sizes = () => [
      sizeNow(table.element, tableSource, 'table-cell', 'height'),
      sizeNow(card.element, cardSource, 'card-body', 'padding'),
    ]
    await density()
    const markup = [table.html(), card.html()]
    expect(sizes()).toEqual([44, 20])

    await wrapper!.get('#slm-density').setValue('compact')
    expect(sizes()).toEqual([32, 15])
    await wrapper!.get('#slm-density').setValue('spacious')
    expect(sizes()).toEqual([52, 30])
    expect([table.html(), card.html()]).toEqual(markup)
  })

  it('reaches the kit in the app: the entry file loads its adapter after the app\'s own tokens', () => {
    const at = (line: string) => appEntry.indexOf(`\nimport '${line}'\n`)
    expect(at('./assets/styles/main.css')).toBeGreaterThan(-1)
    expect(at('@autobot/ui/adapter')).toBeGreaterThan(at('./assets/styles/main.css'))
  })
})
