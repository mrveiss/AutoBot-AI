// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #14779: each Tier-1 primitive, mounted and open, under each theme of both apps. The rules of the
// component's own stylesheet that reach the rendered parts are resolved with the app's token values.
// jsdom does not resolve custom properties across files or lay anything out, so this is not a visual
// check. It also reads what the parts show: the kit adds no words of its own.
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { h, type Component } from 'vue'
import BaseAccordion from '../BaseAccordion.vue'
import BaseDropdownMenu from '../BaseDropdownMenu.vue'
import BasePopover from '../BasePopover.vue'
import BaseSelectMenu from '../BaseSelectMenu.vue'
import BaseTabs from '../BaseTabs.vue'
import BaseTooltip from '../BaseTooltip.vue'
import accordionSource from '../BaseAccordion.vue?raw'
import menuSource from '../BaseDropdownMenu.vue?raw'
import popoverSource from '../BasePopover.vue?raw'
import selectSource from '../BaseSelectMenu.vue?raw'
import tabsSource from '../BaseTabs.vue?raw'
import tooltipSource from '../BaseTooltip.vue?raw'
import { installRekaDomStubs, press } from './rekaTestEnv'
import { APP_THEMES, contrast, neededTokens, tokenResolver, topLevelRules } from './tokenResolve'

interface Primitive {
  name: string
  component: Component
  source: string
  options: Record<string, unknown>
  /** Brings the parts that only exist while open on screen. */
  open?: () => Promise<void>
  /** The rendered parts the app's tokens must reach. */
  parts: string[]
  /** The part that carries the ink, and the paint under it. */
  panel?: string
  /** Every word handed to the component: nothing else may be shown or announced. */
  words: string[]
}

const button = () => h('button', { type: 'button' }, 'Trigger word')

const PRIMITIVES: Primitive[] = [
  {
    name: 'BaseTooltip',
    component: BaseTooltip,
    source: tooltipSource,
    options: { props: { text: 'Hint word' }, slots: { default: button } },
    open: async () => {
      document.querySelector('button')!.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    },
    parts: ['.aui-tooltip__bubble--open'],
    panel: '.aui-tooltip__bubble',
    words: ['Hint word', 'Trigger word'],
  },
  {
    name: 'BasePopover',
    component: BasePopover,
    source: popoverSource,
    options: { props: { label: 'Panel word', open: true }, slots: { trigger: button, default: () => 'Body word' } },
    parts: ['.aui-popover'],
    panel: '.aui-popover',
    words: ['Panel word', 'Trigger word', 'Body word'],
  },
  {
    name: 'BaseDropdownMenu',
    component: BaseDropdownMenu,
    source: menuSource,
    options: {
      props: { open: true, items: [{ key: 'a', label: 'Item word', variant: 'danger', separatorBefore: true }] },
      slots: { trigger: button },
    },
    parts: ['.aui-menu', '.aui-menu__item', '.aui-menu__separator'],
    panel: '.aui-menu',
    words: ['Item word', 'Trigger word'],
  },
  {
    name: 'BaseTabs',
    component: BaseTabs,
    source: tabsSource,
    options: { props: { label: 'List word', items: [{ value: 'a', label: 'Tab word' }] }, slots: { 'panel-a': () => 'Body word' } },
    parts: ['.aui-tabs', '.aui-tabs__list', '.aui-tabs__trigger[data-state="active"]'],
    words: ['List word', 'Tab word', 'Body word'],
  },
  {
    name: 'BaseAccordion',
    component: BaseAccordion,
    source: accordionSource,
    options: {
      props: { defaultValue: 'a', items: [{ value: 'a', label: 'Section word' }] },
      slots: { 'panel-a': () => 'Body word' },
    },
    parts: ['.aui-accordion', '.aui-accordion__trigger', '.aui-accordion__panel'],
    panel: '.aui-accordion',
    words: ['Section word', 'Body word'],
  },
  {
    name: 'BaseSelectMenu',
    component: BaseSelectMenu,
    source: selectSource,
    options: { props: { label: 'Control word', placeholder: 'Empty word', options: [{ value: 'a', label: 'Option word' }] } },
    open: () => press(document.querySelector('[role="combobox"]'), 'Enter'),
    parts: ['.aui-select__trigger', '.aui-select', '.aui-select__option'],
    panel: '.aui-select',
    words: ['Control word', 'Empty word', 'Option word'],
  },
]

/** The `color`, `background`, border, shadow and size declarations that reach *element*, cascaded. */
function reaching(element: Element, source: string): Map<string, string> {
  const css = source.split('<style')[1].replace(/^[^>]*>/, '').split('</style>')[0]
  const won = new Map<string, { value: string; rank: number }>()
  for (const { selectors, body } of topLevelRules(css)) {
    // state pseudo-classes (:hover, :focus-visible, :disabled) are not what is on screen at rest
    const ranks = selectors
      .map((selector) => selector.trim())
      .filter((selector) => !selector.includes(':') && element.matches(selector))
      .map((selector) => selector.match(/\.|\[/g)?.length ?? 0)
    if (!ranks.length) continue
    const rank = Math.max(...ranks)
    for (const [, name, value] of body.matchAll(/(?:^|;)\s*([\w-]+)\s*:\s*([^;]+)/g)) {
      if (rank >= (won.get(name)?.rank ?? -1)) won.set(name, { value: value.trim(), rank })
    }
  }
  return new Map([...won].map(([name, { value }]) => [name, value]))
}

/** What the page shows or announces: text nodes and naming attributes, Reka's injected CSS left out. */
function shownWords(): string[] {
  const words: string[] = []
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  while (walker.nextNode()) {
    if (!walker.currentNode.parentElement?.closest('style')) words.push(walker.currentNode.textContent ?? '')
  }
  const named = ['aria-label', 'aria-description', 'aria-valuetext', 'aria-roledescription', 'title', 'placeholder', 'alt']
  for (const element of document.body.querySelectorAll('*')) {
    words.push(...named.map((attribute) => element.getAttribute(attribute) ?? ''))
  }
  return words.map((word) => word.trim()).filter(Boolean)
}

let wrapper: VueWrapper | undefined

async function render({ component, options, open }: Primitive) {
  wrapper = mount(component, { ...options, attachTo: document.body })
  await flushPromises()
  await open?.()
  await flushPromises()
}

beforeEach(installRekaDomStubs)
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

describe.each(PRIMITIVES)('$name mounted', (primitive) => {
  const { source, parts, panel, words } = primitive

  it('takes a value from every theme of both apps for each token that reaches its parts', async () => {
    await render(primitive)
    const needed = new Set(neededTokens(source))
    const used = parts.flatMap((part) => {
      const element = document.querySelector(part)
      expect(element, part).not.toBeNull()
      const tokens = [...reaching(element!, source).values()]
        .flatMap((value) => [...value.matchAll(/var\(\s*(--aui-[\w-]+)/g)].map((m) => m[1]))
        .filter((token) => needed.has(token))
      expect(tokens.length, `no app token reaches ${part}`).toBeGreaterThan(0)
      return tokens
    })
    for (const { app, attributes } of APP_THEMES) {
      const resolve = tokenResolver(app, attributes)
      for (const token of used) expect(resolve(token), `${app} ${attributes['data-theme']} ${token}`).not.toContain('var(')
    }
  })

  it.runIf(panel)('has readable ink on its own surface in every theme of both apps', async () => {
    await render(primitive)
    const rules = reaching(document.querySelector(panel!)!, source)
    const token = (property: string) => rules.get(property)?.match(/^var\((--aui-[\w-]+)\)$/)?.[1]
    const [ink, paint] = [token('color'), token('background')]
    expect([ink, paint]).not.toContain(undefined)
    for (const { app, theme, attributes } of APP_THEMES) {
      const resolve = tokenResolver(app, attributes)
      expect(contrast(resolve(ink!), resolve(paint!)), `${app} ${theme}`).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('shows and announces only the words it was handed', async () => {
    await render(primitive)
    expect(shownWords().length).toBeGreaterThan(0)
    expect(shownWords().filter((word) => !words.includes(word))).toEqual([])
  })
})

describe('the two apps keep their own colours', () => {
  it('the primary colour of the light theme differs', () => {
    const primary = (app: 'main' | 'slm') => tokenResolver(app, { 'data-theme': 'light' })('--aui-color-primary')
    expect(primary('main')).not.toBe(primary('slm'))
  })
})
