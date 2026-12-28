// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #14779: the kit's interaction primitives in a real right-to-left language. The Arabic messages are
// loaded the way the app loads them; no component is told a direction, each takes it from the page.
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { h } from 'vue'
import { BaseAccordion, BaseDropdownMenu, BasePopover, BaseSelectMenu, BaseTabs, BaseTooltip } from '@autobot/ui'
import i18n, { loadLocaleMessages, setLocale } from '@/i18n'
import { installRekaDomStubs, press } from '../../../../libs/autobot-ui/src/components/__tests__/rekaTestEnv'

const ARABIC = /[\u0600-\u06ff]/
/** Loading a locale file takes seconds on a busy machine (#14854). */
const LOAD_TIMEOUT_MS = 120_000

const save = () => i18n.global.t('common.save')
const cancel = () => i18n.global.t('common.cancel')
const remove = () => i18n.global.t('common.delete')
/** Three, so that the next one and the last one differ: the arrow keys go round at the ends. */
const choices = () => [
  { value: 'save', label: save() },
  { value: 'cancel', label: cancel() },
  { value: 'delete', label: remove() },
]

let wrapper: VueWrapper | undefined

beforeAll(async () => {
  await loadLocaleMessages('en')
  await setLocale('ar')
}, LOAD_TIMEOUT_MS)

afterAll(async () => {
  await setLocale('en')
  localStorage.clear()
  document.documentElement.removeAttribute('dir')
  document.documentElement.removeAttribute('lang')
})

beforeEach(installRekaDomStubs)
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

const one = (selector: string) => document.querySelector<HTMLElement>(selector)
const directionOf = (element: Element | null) => element?.closest('[dir]')?.getAttribute('dir')
const button = (attributes: Record<string, unknown> = {}) => h('button', { type: 'button', ...attributes }, save())

describe('the interaction primitives in Arabic', () => {
  it('the locale is loaded, and turns the page round', () => {
    expect(document.documentElement.dir).toBe('rtl')
    expect(document.documentElement.lang).toBe('ar')
    expect(save()).toMatch(ARABIC)
    expect(cancel()).toMatch(ARABIC)
  })

  it('BaseTabs: the next tab is on the left', async () => {
    wrapper = mount(BaseTabs, { props: { items: choices(), label: save(), defaultValue: 'save' }, attachTo: document.body })
    const [first, second] = [...document.querySelectorAll<HTMLElement>('[role="tab"]')]
    expect(second.textContent).toMatch(ARABIC)
    first.focus()
    await press(document.activeElement, 'ArrowLeft')
    await vi.waitFor(() => expect(document.activeElement).toBe(second))
    await press(document.activeElement, 'ArrowRight')
    await vi.waitFor(() => expect(document.activeElement).toBe(first))
  })

  it('BaseAccordion: side by side, the next section is on the left', async () => {
    wrapper = mount(BaseAccordion, { props: { items: choices(), orientation: 'horizontal' }, attachTo: document.body })
    const [first, second] = [...document.querySelectorAll<HTMLElement>('button[aria-expanded]')]
    first.focus()
    await press(document.activeElement, 'ArrowLeft')
    await vi.waitFor(() => expect(document.activeElement).toBe(second))
  })

  it('BaseDropdownMenu opens from right to left', async () => {
    wrapper = mount(BaseDropdownMenu, {
      props: { items: choices().map(({ value, label }) => ({ key: value, label })) },
      slots: { trigger: () => button() },
      attachTo: document.body,
    })
    one('button')!.focus()
    await press(document.activeElement, 'Enter')
    await vi.waitFor(() => expect(one('[role="menu"]')).not.toBeNull())
    expect(directionOf(one('[role="menu"]'))).toBe('rtl')
    expect(one('[role="menuitem"]')?.textContent).toMatch(ARABIC)
  })

  it('BaseSelectMenu opens from right to left', async () => {
    wrapper = mount(BaseSelectMenu, { props: { options: choices(), label: save(), modelValue: 'save' }, attachTo: document.body })
    one('[role="combobox"]')!.focus()
    await press(document.activeElement, 'Enter')
    await vi.waitFor(() => expect(one('[role="listbox"]')).not.toBeNull())
    expect(directionOf(one('[role="listbox"]'))).toBe('rtl')
    expect(one('[role="option"]')?.textContent).toMatch(ARABIC)
  })

  it('BasePopover opens from right to left, under its Arabic name', async () => {
    wrapper = mount(BasePopover, {
      props: { label: save() },
      slots: { trigger: () => button(), default: () => h('p', cancel()) },
      attachTo: document.body,
    })
    one('button')!.click()
    await vi.waitFor(() => expect(one('[role="dialog"]')).not.toBeNull())
    expect(directionOf(one('[role="dialog"]'))).toBe('rtl')
    expect(one('[role="dialog"]')?.getAttribute('aria-label')).toMatch(ARABIC)
  })

  it('BaseTooltip keeps the direction of the page', async () => {
    wrapper = mount(BaseTooltip, {
      props: { text: cancel() },
      slots: { default: ({ describedby }: { describedby: string }) => button({ 'aria-describedby': describedby }) },
      attachTo: document.body,
    })
    await wrapper.get('button').trigger('focusin')
    const bubble = wrapper.get('[role="tooltip"]')
    expect(bubble.classes()).toContain('aui-tooltip__bubble--open')
    expect(bubble.text()).toMatch(ARABIC)
    expect(bubble.element.closest('[dir]')).toBe(document.documentElement)
  })
})
