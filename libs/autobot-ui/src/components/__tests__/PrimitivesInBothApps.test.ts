// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #14779: the six interaction primitives, mounted and opened, under the tokens of every theme of both
// apps. AppTokens.render.test.ts reads the stylesheets; this one reads what the rendered elements get.
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { h } from 'vue'
import BaseAccordion from '../BaseAccordion.vue'
import accordionSource from '../BaseAccordion.vue?raw'
import BaseDropdownMenu from '../BaseDropdownMenu.vue'
import menuSource from '../BaseDropdownMenu.vue?raw'
import BasePopover from '../BasePopover.vue'
import popoverSource from '../BasePopover.vue?raw'
import BaseSelectMenu from '../BaseSelectMenu.vue'
import selectSource from '../BaseSelectMenu.vue?raw'
import BaseTabs from '../BaseTabs.vue'
import tabsSource from '../BaseTabs.vue?raw'
import BaseTooltip from '../BaseTooltip.vue'
import tooltipSource from '../BaseTooltip.vue?raw'
import { APP_THEMES, contrast } from './appThemes'
import { painter } from './paintResolve'
import { installRekaDomStubs, press } from './rekaTestEnv'
import { tokenResolver } from './tokenResolve'

const button = (attributes: Record<string, unknown> = {}) => h('button', { type: 'button', ...attributes }, 'Trigger')
const CHOICES = [
  { value: 'one', label: 'First' },
  { value: 'two', label: 'Second' },
]

interface Primitive {
  name: string
  source: string
  render: () => VueWrapper
  /** Opens it from its trigger; what is always visible needs none. */
  open?: (trigger: HTMLElement) => Promise<void>
  /** Text that is there once it is open. */
  shows: string[]
}

const attachTo = document.body
const click = async (trigger: HTMLElement) => trigger.click()
const enter = async (trigger: HTMLElement) => {
  trigger.focus()
  await press(trigger, 'Enter')
}

const PRIMITIVES: Primitive[] = [
  {
    name: 'BaseTooltip',
    source: tooltipSource,
    render: () =>
      mount(BaseTooltip, {
        props: { text: 'Hint' },
        slots: { default: ({ describedby }: { describedby: string }) => button({ 'aria-describedby': describedby }) },
        attachTo,
      }),
    open: async (trigger) => void trigger.dispatchEvent(new FocusEvent('focusin', { bubbles: true })),
    shows: ['Hint'],
  },
  {
    name: 'BasePopover',
    source: popoverSource,
    render: () =>
      mount(BasePopover, {
        props: { label: 'Filter' },
        slots: { trigger: () => button(), default: () => h('p', 'Inside') },
        attachTo,
      }),
    open: click,
    shows: ['Inside'],
  },
  {
    name: 'BaseDropdownMenu',
    source: menuSource,
    render: () =>
      mount(BaseDropdownMenu, {
        props: { items: [{ key: 'move', label: 'Move' }, { key: 'delete', label: 'Delete', variant: 'error', separatorBefore: true }] },
        slots: { trigger: () => button() },
        attachTo,
      }),
    open: enter,
    shows: ['Move', 'Delete'],
  },
  ...(['underline', 'pill'] as const).map((variant) => ({
    name: `BaseTabs, ${variant}`,
    source: tabsSource,
    render: () =>
      mount(BaseTabs, {
        props: { items: CHOICES, label: 'Parts', defaultValue: 'one', variant },
        slots: { 'panel-one': 'Panel' },
        attachTo,
      }),
    shows: ['First', 'Second', 'Panel'],
  })),
  ...(['default', 'flush'] as const).map((variant) => ({
    name: `BaseAccordion, ${variant}`,
    source: accordionSource,
    render: () =>
      mount(BaseAccordion, {
        props: { items: CHOICES, defaultValue: 'one', variant },
        slots: { 'panel-one': 'Panel' },
        attachTo,
      }),
    shows: ['First', 'Second', 'Panel'],
  })),
  ...(['default', 'subtle'] as const).map((variant) => ({
    name: `BaseSelectMenu, ${variant}`,
    source: selectSource,
    render: () =>
      mount(BaseSelectMenu, {
        props: { options: CHOICES, label: 'Colour', modelValue: 'one', variant },
        attachTo,
      }),
    open: enter,
    shows: ['First', 'Second'],
  })),
]

const hasOwnText = (element: Element) =>
  [...element.childNodes].some((node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim())
const written = () => [...document.body.querySelectorAll('*:not(style)')].filter(hasOwnText)

let wrapper: VueWrapper | undefined

beforeEach(installRekaDomStubs)
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  document.body.innerHTML = ''
})

async function renderOpen({ render, open }: Primitive): Promise<void> {
  wrapper = render()
  await flushPromises()
  await open?.(document.querySelector<HTMLElement>('button')!)
  await flushPromises()
}

describe.each(PRIMITIVES)('$name renders under both apps', (primitive) => {
  it.each(APP_THEMES)('$app, $theme', async ({ app, attributes }) => {
    await renderOpen(primitive)
    const text = written()
    expect(text.map((element) => element.textContent?.trim())).toEqual(expect.arrayContaining(primitive.shows))

    const paint = painter(primitive.source, tokenResolver(app, attributes))
    const parts = [...document.body.querySelectorAll('[class*="aui-"]')]
    const values = parts.flatMap((element) => [...paint.properties(element).values()])
    expect(values.length).toBeGreaterThan(parts.length)
    expect(values.filter((value) => !value || value.includes('var('))).toEqual([])

    const faint = text.flatMap((element) => {
      const { ink, ground } = paint.colours(element)
      return contrast(ink, ground) < 4.5 ? [`${element.textContent?.trim()}: ${ink} on ${ground}`] : []
    })
    expect(faint).toEqual([])
  })
})

describe('what the check above would report', () => {
  const element = () => {
    document.body.innerHTML = '<div class="aui-x"><p>Text</p></div>'
    return document.querySelector('p')!
  }
  const read = (css: string) => painter(`<style>.aui-x { ${css} }</style>`, tokenResolver('slm', { 'data-theme': 'light' }))

  it('text in the colour it stands on', () => {
    const { ink, ground } = read('color: var(--aui-color-surface); background: var(--aui-color-surface);').colours(element())
    expect(contrast(ink, ground)).toBe(1)
  })

  it('a token neither app declares', () => {
    const parent = element().parentElement!
    expect(() => read('padding: var(--aui-no-such-token);').properties(parent)).toThrow('not declared')
  })
})
