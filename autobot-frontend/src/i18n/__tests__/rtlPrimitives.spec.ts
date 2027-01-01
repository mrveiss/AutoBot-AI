// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The kit's six Tier-1 primitives under a real right-to-left locale (#14779): the app's own
 * setLocale() loads ar.json and sets html[dir], the words are that file's, and no primitive is
 * passed a `dir`.
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { h, type Component } from 'vue'
import {
  BaseAccordion,
  BaseDropdownMenu,
  BasePopover,
  BaseSelectMenu,
  BaseTabs,
  BaseTooltip,
} from '@autobot/ui'
import i18n, { setLocale } from '@/i18n'

let wrapper: VueWrapper | undefined

const t = (key: string): string => i18n.global.t(key)

async function render(component: Component, options: Record<string, unknown>) {
  wrapper = mount(component, { ...options, attachTo: document.body })
  await flushPromises()
}

// not the kit's rekaTestEnv: it imports `vitest` from libs/, where CI has installed nothing when the app's tests run
async function press(target: Element | null, key: string) {
  expect(target, `no element to press ${key} on`).not.toBeNull()
  target!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }))
  await new Promise((resolve) => setTimeout(resolve, 0))
  await flushPromises()
}

const button = () => h('button', { type: 'button' }, t('common.actions'))
const find = (selector: string) => document.querySelector<HTMLElement>(selector)
const directionOf = (selector: string) => find(selector)?.closest('[dir]')?.getAttribute('dir')

// each locale file is large: load both once, outside any test's own time budget (#14854)
beforeAll(async () => {
  await setLocale('en')
  await setLocale('ar')
}, 120_000)

beforeEach(async () => {
  const proto = window.HTMLElement.prototype
  proto.scrollIntoView ??= () => {}
  proto.hasPointerCapture ??= () => false
  proto.releasePointerCapture ??= () => {}
  await setLocale('ar')
})

afterEach(async () => {
  wrapper?.unmount()
  wrapper = undefined
  document.body.replaceChildren()
  await setLocale('en')
  localStorage.clear()
})

describe('Tier-1 primitives in Arabic', () => {
  it('the locale is real: right to left, with its own words', () => {
    expect(document.documentElement.getAttribute('dir')).toBe('rtl')
    expect(t('common.save')).toMatch(/[\u0600-\u06FF]/)
  })

  it('BaseTooltip has no direction of its own: it inherits the document element\'s', async () => {
    await render(BaseTooltip, { props: { text: t('common.save') }, slots: { default: button } })
    expect(find('[role="tooltip"]')?.textContent?.trim()).toBe(t('common.save'))
    expect(find('[role="tooltip"]')?.closest('[dir]')).toBe(document.documentElement)
  })

  it('BasePopover', async () => {
    await render(BasePopover, { props: { label: t('common.search'), open: true }, slots: { trigger: button } })
    expect(find('[role="dialog"]')?.getAttribute('aria-label')).toBe(t('common.search'))
    expect(directionOf('[role="dialog"]')).toBe('rtl')
  })

  it('BaseDropdownMenu', async () => {
    const items = [{ key: 'edit', label: t('common.edit') }]
    await render(BaseDropdownMenu, { props: { items, open: true }, slots: { trigger: button } })
    expect(find('[role="menuitem"]')?.textContent?.trim()).toBe(t('common.edit'))
    expect(directionOf('[role="menu"]')).toBe('rtl')
  })

  it('BaseAccordion: a horizontal one moves on to the next section with ArrowLeft', async () => {
    const items = ['common.name', 'common.refresh'].map((key) => ({ value: key, label: t(key) }))
    await render(BaseAccordion, { props: { items, orientation: 'horizontal' } })
    const triggers = () => Array.from(document.querySelectorAll<HTMLElement>('button'))
    expect(triggers()[0].textContent?.trim()).toBe(t('common.name'))

    triggers()[0].focus()
    await press(triggers()[0], 'ArrowLeft')
    expect(document.activeElement).toBe(triggers()[1])
  })

  it('BaseSelectMenu', async () => {
    const options = [{ value: 'delete', label: t('common.delete') }]
    await render(BaseSelectMenu, { props: { options, label: t('common.actions') } })
    await press(find('[role="combobox"]'), 'Enter')
    expect(find('[role="option"]')?.textContent?.trim()).toBe(t('common.delete'))
    expect(directionOf('[role="listbox"]')).toBe('rtl')
  })

  it('BaseTabs: the arrows follow the locale, also when it changes while mounted', async () => {
    const items = ['common.save', 'common.cancel', 'common.close'].map((key) => ({ value: key, label: t(key) }))
    await render(BaseTabs, { props: { items, label: t('common.actions') } })
    const tabs = () => Array.from(document.querySelectorAll<HTMLElement>('[role="tab"]'))
    expect(tabs()[0].textContent?.trim()).toBe(t('common.save'))
    expect(directionOf('[role="tablist"]')).toBe('rtl')

    tabs()[0].focus()
    await press(tabs()[0], 'ArrowLeft')
    expect(document.activeElement).toBe(tabs()[1])

    await setLocale('en')
    await flushPromises()
    expect(directionOf('[role="tablist"]')).toBe('ltr')
    await press(tabs()[1], 'ArrowRight')
    expect(document.activeElement).toBe(tabs()[2])
  })
})
