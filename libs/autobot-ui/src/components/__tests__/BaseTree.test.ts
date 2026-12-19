// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseTree (#14780): roles and aria attributes, the v-models, accessors, slots, the empty state and
// every key of the WAI-ARIA tree keyboard map (roving tabindex).

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import BaseTree from '../BaseTree.vue'

const items = [
  { id: 'a', label: 'Alpha', children: [{ id: 'a1', label: 'Alpha one' }, { id: 'a2', label: 'Alpha two' }] },
  { id: 'b', label: 'Beta' },
  { id: 'c', label: 'Gamma', children: [{ id: 'c1', label: 'Gamma one' }] },
]

function render(props: Record<string, unknown> = {}, slots: Record<string, string> = {}) {
  return mount(BaseTree, {
    props: { items, label: 'Things', expanded: new Set(['a']), selected: null, ...props },
    slots,
    attachTo: document.body,
  })
}

const row = (w: ReturnType<typeof render>, key: string) =>
  w.findAll('[role="treeitem"]').find((n) => n.attributes('data-tree-key') === key)!

async function press(w: ReturnType<typeof render>, key: string, from: string) {
  const el = row(w, from)
  el.element.focus()
  await el.trigger('keydown', { key })
  await w.vm.$nextTick()
}

const focusedKey = () => (document.activeElement as HTMLElement | null)?.dataset.treeKey

describe('BaseTree structure and ARIA', () => {
  it('is a tree named by label, with treeitems, groups and aria-level', () => {
    const w = render()
    expect(w.find('[role="tree"]').attributes('aria-label')).toBe('Things')
    expect(w.findAll('[role="group"]')).toHaveLength(1)
    expect(row(w, 'a').attributes('aria-level')).toBe('1')
    expect(row(w, 'a1').attributes('aria-level')).toBe('2')
  })

  it('aria-expanded only on items with children; closed items hide their group', () => {
    const w = render()
    expect(row(w, 'a').attributes('aria-expanded')).toBe('true')
    expect(row(w, 'c').attributes('aria-expanded')).toBe('false')
    expect(row(w, 'b').attributes('aria-expanded')).toBeUndefined()
    expect(row(w, 'c1')).toBeUndefined()
  })

  it('aria-selected follows v-model:selected', () => {
    const w = render({ selected: 'b' })
    expect(row(w, 'b').attributes('aria-selected')).toBe('true')
    expect(row(w, 'a').attributes('aria-selected')).toBe('false')
  })

  it('roving tabindex: exactly one item is tabbable (selected, else first)', () => {
    const tabbable = (w: ReturnType<typeof render>) =>
      w
        .findAll('[role="treeitem"]')
        .filter((n) => n.attributes('tabindex') === '0')
        .map((n) => n.attributes('data-tree-key'))
    expect(tabbable(render())).toEqual(['a'])
    expect(tabbable(render({ selected: 'b' }))).toEqual(['b'])
  })

  it('uses custom accessors', () => {
    const nodes = [{ key: 'x', name: 'Ex', kids: [{ key: 'y', name: 'Why' }] }]
    const w = render({
      items: nodes,
      expanded: new Set(['x']),
      getKey: (n: { key: string }) => n.key,
      getLabel: (n: { name: string }) => n.name,
      getChildren: (n: { kids?: unknown[] }) => n.kids,
    })
    expect(w.text()).toContain('Why')
    expect(row(w, 'y').attributes('aria-level')).toBe('2')
  })
})

describe('BaseTree models and slots', () => {
  it('chevron click toggles and emits update:expanded with a new Set', async () => {
    const w = render()
    await row(w, 'c').find('.aui-tree__chevron').trigger('click')
    expect(w.emitted('update:expanded')![0][0]).toEqual(new Set(['a', 'c']))
    await row(w, 'a').find('.aui-tree__chevron').trigger('click')
    expect(w.emitted('update:expanded')![1][0]).toEqual(new Set(['c']))
  })

  it('row click selects and activates, without toggling', async () => {
    const w = render()
    await row(w, 'b').find('.aui-tree__row').trigger('click')
    expect(w.emitted('update:selected')![0]).toEqual(['b'])
    expect(w.emitted('activate')![0]).toEqual([items[1]])
    expect(w.emitted('update:expanded')).toBeUndefined()
  })

  it('works uncontrolled: expanding shows the children', async () => {
    const w = mount(BaseTree, { props: { items, label: 'Things' } })
    await w.find('[data-tree-key="a"] .aui-tree__chevron').trigger('click')
    expect(w.find('[data-tree-key="a1"]').exists()).toBe(true)
  })

  it('label, icon and actions slots get the item scope, down the levels', () => {
    const w = render(
      {},
      {
        label: '<template #label="{ label, level }">{{ level }}:{{ label }}</template>',
        icon: '<template #icon="{ hasChildren }">{{ hasChildren ? "dir" : "leaf" }}</template>',
        actions: '<template #actions="{ item }"><b class="act">{{ item.id }}</b></template>',
      },
    )
    expect(row(w, 'a1').text()).toContain('2:Alpha one')
    expect(row(w, 'a').text()).toContain('dir')
    expect(row(w, 'a1').text()).toContain('leaf')
    expect(w.findAll('.act').length).toBe(5)
  })

  it('the node slot replaces the whole row content', () => {
    const w = render({}, { node: '<template #node="{ item }"><i class="mine">{{ item.id }}</i></template>' })
    expect(row(w, 'b').find('.mine').text()).toBe('b')
    expect(row(w, 'b').find('.aui-tree__label').exists()).toBe(false)
  })

  it('renders the empty slot and no tree when there are no items', () => {
    const w = render({ items: [] }, { empty: 'Nothing' })
    expect(w.find('[role="tree"]').exists()).toBe(false)
    expect(w.text()).toBe('Nothing')
  })
})

describe('BaseTree keyboard (WAI-ARIA tree)', () => {
  it('ArrowDown and ArrowUp move between visible items', async () => {
    const w = render()
    await press(w, 'ArrowDown', 'a')
    expect(focusedKey()).toBe('a1')
    await press(w, 'ArrowUp', 'a1')
    expect(focusedKey()).toBe('a')
  })

  it('ArrowDown skips the children of a closed item', async () => {
    const w = render()
    await press(w, 'ArrowDown', 'b')
    expect(focusedKey()).toBe('c')
    await press(w, 'ArrowUp', 'c')
    expect(focusedKey()).toBe('b')
  })

  it('ArrowRight expands a closed item, then moves to its first child', async () => {
    const w = render()
    await press(w, 'ArrowRight', 'c')
    expect(w.emitted('update:expanded')![0][0]).toEqual(new Set(['a', 'c']))
    await press(w, 'ArrowRight', 'a')
    expect(focusedKey()).toBe('a1')
  })

  it('ArrowRight on a leaf does nothing', async () => {
    const w = render()
    await press(w, 'ArrowRight', 'b')
    expect(w.emitted('update:expanded')).toBeUndefined()
    expect(focusedKey()).toBe('b')
  })

  it('ArrowLeft collapses an open item, or moves a closed one to its parent', async () => {
    const w = render()
    await press(w, 'ArrowLeft', 'a2')
    expect(focusedKey()).toBe('a')
    await press(w, 'ArrowLeft', 'a')
    expect(w.emitted('update:expanded')![0][0]).toEqual(new Set())
  })

  it('Home and End jump to the first and last visible item', async () => {
    const w = render()
    await press(w, 'End', 'a')
    expect(focusedKey()).toBe('c')
    await press(w, 'Home', 'c')
    expect(focusedKey()).toBe('a')
  })

  it('Enter and Space select and activate', async () => {
    const w = render()
    await press(w, 'Enter', 'b')
    await press(w, ' ', 'a')
    expect(w.emitted('update:selected')).toEqual([['b'], ['a']])
    expect(w.emitted('activate')).toHaveLength(2)
  })

  it('ignores keys from a control inside a row and unmapped keys', async () => {
    const w = render({}, { actions: '<template #actions><button class="inner">x</button></template>' })
    const button = row(w, 'b').find('.inner')
    await button.trigger('keydown', { key: 'Enter' })
    await press(w, 'a', 'b')
    expect(w.emitted('update:selected')).toBeUndefined()
  })
})
