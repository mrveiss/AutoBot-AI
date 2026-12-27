// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #14779: the kit follows the reading direction. The apps set `dir` on <html> per locale (ar, fa, he and
// ur are right-to-left), so a component places things at the reading start or end, never at a fixed side.
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { h } from 'vue'
import BasePopover from '../BasePopover.vue'
import BaseTooltip from '../BaseTooltip.vue'
import drawerSource from '../BaseDrawer.vue?raw'
import switchSource from '../BaseSwitch.vue?raw'
import tableSource from '../BaseTable.vue?raw'
import treeItemSource from '../BaseTreeItem.vue?raw'
import { installRekaDomStubs, press } from './rekaTestEnv'

const SOURCES = import.meta.glob<string>('../*.vue', { query: '?raw', import: 'default', eager: true })

/** A declaration or class that names a side of the screen instead of the reading start or end. */
const FIXED_SIDE =
  /(?:^|[\s;{])(?:(?:margin|padding|border)-(?:left|right)(?:-\w+)?|left|right|text-align:\s*(?:left|right)(?:\s*!important)?|float)\s*[:;}]/gm

/** What may name a side, with the reason. */
const ALLOWED: Record<string, { count: number; why: string }> = {
  'BaseTable.vue': { count: 3, why: 'the sort arrow is a triangle made of borders; digits line up on the right' },
  'BaseTooltip.vue': { count: 4, why: 'centred, or placed on the side the caller names' },
  'ToastContainer.vue': { count: 3, why: 'toasts keep one corner of the screen in every language' },
}

const styleOf = (source: string) => (source.split('<style')[1] ?? '').replace(/\/\*[\s\S]*?\*\//g, '')

describe('styles name the reading direction, not a side', () => {
  it('a planted fixed side is found, and a logical one is not', () => {
    for (const css of ['{ margin-left: 4px; }', '{ right: 0; }', '{ text-align: left; }', '{ text-align: right !important; }', '{ text-align: left }', '{\n  border-left: 1px; }'])
      expect(css.match(FIXED_SIDE), css).toHaveLength(1)
    for (const css of ['{ margin-inline-start: 4px; }', '{ inset-inline-end: 0; }', '{ text-align: start; }'])
      expect(css.match(FIXED_SIDE), css).toBeNull()
  })

  it.each(Object.entries(SOURCES))('%s', (file, source) => {
    const found = styleOf(source).match(FIXED_SIDE) ?? []
    expect(found, 'use margin-inline-start, inset-inline-end, text-align: start, ...').toHaveLength(
      ALLOWED[file.replace(/^(?:\.\.\/)+/, '')]?.count ?? 0,
    )
  })
})

describe('what moves sideways moves the other way in RTL', () => {
  const rtlRule = (source: string, selector: string) =>
    styleOf(source).split(`[dir='rtl'] ${selector}`)[1]?.match(/\{([^}]*)\}/)?.[1] ?? ''

  it('the switch thumb goes to the left when it is on, and stays in its track', () => {
    expect(rtlRule(switchSource, '.aui-switch--on .aui-switch__thumb')).toContain(
      'translateX(calc(var(--aui-switch-h) - var(--aui-switch-w)))',
    )
  })

  it('the drawer slides out to the left', () => {
    expect(rtlRule(drawerSource, '.aui-drawer-leave-to .aui-drawer')).toContain('translateX(-100%)')
  })

  it('a closed tree branch and a closed table group point to the left', () => {
    const closed = '.aui-tree__chevron:not(.aui-tree__chevron--leaf):not(.aui-tree__chevron--open)::before'
    expect(rtlRule(treeItemSource, closed)).toContain('rotate(225deg)')
    expect(rtlRule(tableSource, '.aui-table__arrow--closed')).toContain('rotate(90deg)')
  })
})

describe('the floating primitives under a right-to-left document', () => {
  let wrapper: VueWrapper | undefined

  beforeEach(() => {
    installRekaDomStubs()
    document.documentElement.dir = 'rtl'
  })
  afterEach(() => {
    wrapper?.unmount()
    wrapper = undefined
    document.documentElement.removeAttribute('dir')
    document.body.innerHTML = ''
  })

  const trigger = () => document.querySelector<HTMLElement>('[data-testid="trigger"]')!

  it('BasePopover opens, reads right to left, and gives focus back on Escape', async () => {
    wrapper = mount(BasePopover, {
      props: { label: 'Filter options' },
      slots: {
        trigger: () => h('button', { type: 'button', 'data-testid': 'trigger' }, 'Open'),
        default: () => h('input', { 'data-testid': 'field' }),
      },
      attachTo: document.body,
    })
    trigger().focus()
    trigger().click()
    await flushPromises()
    const panel = document.querySelector('[role="dialog"]')
    expect(panel?.getAttribute('aria-label')).toBe('Filter options')
    expect(panel?.closest('[dir]')?.getAttribute('dir')).toBe('rtl')

    await press(document.activeElement, 'Escape')
    await flushPromises()
    expect(document.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement).toBe(trigger())
  })

  it('BaseTooltip opens on focus, keeps the direction of the page, and closes on Escape', async () => {
    wrapper = mount(BaseTooltip, {
      props: { text: 'Hint' },
      slots: {
        default: ({ describedby }: { describedby: string }) =>
          h('button', { type: 'button', 'data-testid': 'trigger', 'aria-describedby': describedby }, 'Trigger'),
      },
      attachTo: document.body,
    })
    const bubble = wrapper.get('[role="tooltip"]')
    await wrapper.get('button').trigger('focusin')
    expect(bubble.classes()).toContain('aui-tooltip__bubble--open')
    // nothing between the bubble and <html> sets a direction of its own
    expect(bubble.element.closest('[dir]')).toBe(document.documentElement)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await wrapper.vm.$nextTick()
    expect(bubble.classes()).not.toContain('aui-tooltip__bubble--open')
  })
})
