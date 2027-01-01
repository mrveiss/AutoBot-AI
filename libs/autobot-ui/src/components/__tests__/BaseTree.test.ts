// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseTree (#14780): roles and aria attributes, the v-models, accessors, slots, the empty state and
// every key of the WAI-ARIA tree keyboard map (roving tabindex).

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import BaseTree from '../BaseTree.vue'
import itemSource from '../BaseTreeItem.vue?raw'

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

describe('BaseTree names and hit areas', () => {
  it('without getName leaves a treeitem to be named by what its row shows', () => {
    const w = render({}, { node: '<template #node="{ item }">{{ item.label }} <b>paused</b></template>' })
    expect(w.findAll('[role="treeitem"][aria-label]')).toHaveLength(0)
    expect(row(w, 'b').text()).toBe('Beta paused')
  })

  it('with getName names a treeitem by it, and by its content where it returns nothing', () => {
    const getName = (item: { id: string; label: string }) => (item.id === 'b' ? undefined : `${item.label}, 2`)
    const w = render({ getName }, { actions: '<template #actions><button>Delete</button></template>' })
    expect(row(w, 'a').attributes('aria-label')).toBe('Alpha, 2')
    expect(row(w, 'b').attributes('aria-label')).toBeUndefined()
  })

  // jsdom applies no scoped styles, so the 24px target is read from the component's style block.
  it('gives the chevron a 24px hit area, and none to a leaf', () => {
    expect(itemSource).toMatch(/\.aui-tree__chevron:not\(\.aui-tree__chevron--leaf\)::after \{[^}]*inset: calc\(50% - 12px\);/)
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

  it.each(['altKey', 'ctrlKey', 'metaKey'])('leaves a key with %s to the browser', async (modifier) => {
    const w = render()
    const el = row(w, 'a').element
    el.focus()
    const event = new KeyboardEvent('keydown', { key: 'ArrowDown', [modifier]: true, bubbles: true, cancelable: true })
    el.dispatchEvent(event)
    await w.vm.$nextTick()
    expect(event.defaultPrevented).toBe(false)
    expect(focusedKey()).toBe('a')
  })

  it('ignores keys from a control inside a row and unmapped keys', async () => {
    const w = render({}, { actions: '<template #actions><button class="inner">x</button></template>' })
    const button = row(w, 'b').find('.inner')
    await button.trigger('keydown', { key: 'Enter' })
    await press(w, 'a', 'b')
    expect(w.emitted('update:selected')).toBeUndefined()
  })

  it('a click on a slotted control does not activate the row; the label still does', async () => {
    const w = render({}, { actions: '<template #actions><button class="inner">x</button></template>' })
    await row(w, 'b').find('.inner').trigger('click')
    expect(w.emitted('update:selected')).toBeUndefined()
    expect(w.emitted('activate')).toBeUndefined()
    await row(w, 'b').find('.aui-tree__label').trigger('click')
    expect(w.emitted('update:selected')![0]).toEqual(['b'])
    expect(w.emitted('activate')![0]).toEqual([items[1]])
  })
})

const tabbable = (w: ReturnType<typeof render>) =>
  w
    .findAll('[role="treeitem"]')
    .filter((n) => n.attributes('tabindex') === '0')
    .map((n) => n.attributes('data-tree-key'))

describe('BaseTree focus and levels', () => {
  const deep = [
    { id: 'r', label: 'Root', children: [{ id: 'r1', label: 'One', children: [{ id: 'r11', label: 'Deep' }] }] },
  ]

  it('aria-level counts every nested level', () => {
    const w = render({ items: deep, expanded: new Set(['r', 'r1']) })
    expect(['r', 'r1', 'r11'].map((k) => row(w, k).attributes('aria-level'))).toEqual(['1', '2', '3'])
  })

  it('focus stays on an item that ArrowLeft collapses', async () => {
    const w = render()
    await press(w, 'ArrowLeft', 'a')
    expect(focusedKey()).toBe('a')
    expect(tabbable(w)).toEqual(['a'])
  })

  it('exactly one item is tabbable after ArrowDown, and it is the focused one', async () => {
    const w = render()
    await press(w, 'ArrowDown', 'a')
    expect(tabbable(w)).toEqual(['a1'])
  })

  // A preceding enabled sibling: were the tab stop to fall back to "the first row" it would land on `s`.
  const withSibling = [{ id: 's', label: 'Sibling' }, ...deep]

  it('a chevron collapse over the focused grandchild lands the tab stop on the collapsed item', async () => {
    const w = render({ items: withSibling, expanded: new Set(['r', 'r1']) })
    row(w, 'r11').element.focus()
    await w.vm.$nextTick()
    expect(tabbable(w)).toEqual(['r11'])
    await row(w, 'r').find('.aui-tree__chevron').trigger('click')
    expect(tabbable(w)).toEqual(['r'])
  })

  it('a chevron collapse over the focused child lands the tab stop on the parent, not the first row', async () => {
    const w = render({ items: [{ id: 's', label: 'Sibling' }, ...items], expanded: new Set(['a']) })
    row(w, 'a2').element.focus()
    await w.vm.$nextTick()
    await row(w, 'a').find('.aui-tree__chevron').trigger('click')
    expect(tabbable(w)).toEqual(['a'])
  })
})

describe('BaseTree disabled items', () => {
  const list = [
    { id: 'a', label: 'Alpha' },
    { id: 'b', label: 'Beta', disabled: true },
    { id: 'c', label: 'Gamma' },
    { id: 'd', label: 'Delta', disabled: true },
  ]

  it('sets aria-disabled only on disabled items', () => {
    const w = render({ items: list })
    expect(row(w, 'b').attributes('aria-disabled')).toBe('true')
    expect(row(w, 'a').attributes('aria-disabled')).toBeUndefined()
  })

  it('arrows skip disabled rows', async () => {
    const w = render({ items: list })
    await press(w, 'ArrowDown', 'a')
    expect(focusedKey()).toBe('c')
    await press(w, 'ArrowUp', 'c')
    expect(focusedKey()).toBe('a')
  })

  it('Home and End land on the first and last enabled rows', async () => {
    const w = render({ items: [{ id: 'x', label: 'X', disabled: true }, ...list.slice(2)] })
    await press(w, 'End', 'c')
    expect(focusedKey()).toBe('c')
    await press(w, 'Home', 'c')
    expect(focusedKey()).toBe('c')
  })

  it('click, Enter and Space do nothing on a disabled row', async () => {
    const w = render({ items: list })
    await row(w, 'b').find('.aui-tree__row').trigger('click')
    await press(w, 'Enter', 'b')
    await press(w, ' ', 'b')
    expect(w.emitted('update:selected')).toBeUndefined()
    expect(w.emitted('activate')).toBeUndefined()
  })

  it('a disabled first item is never the tab stop', () => {
    expect(tabbable(render({ items: list.slice(1) }))).toEqual(['c'])
  })

  it('accepts a custom getDisabled accessor', async () => {
    const w = render({ items: list.slice(0, 1), getDisabled: () => true })
    await row(w, 'a').find('.aui-tree__row').trigger('click')
    expect(w.emitted('activate')).toBeUndefined()
  })

  const nested = [
    {
      id: 'top',
      label: 'Top',
      children: [
        {
          id: 'mid',
          label: 'Mid',
          disabled: true,
          children: [{ id: 'leaf', label: 'Leaf' }],
        },
        { id: 'kid', label: 'Kid' },
      ],
    },
  ]

  it('ArrowLeft passes over a disabled parent to the nearest enabled ancestor', async () => {
    const w = render({ items: nested, expanded: new Set(['top', 'mid']) })
    await press(w, 'ArrowLeft', 'leaf')
    expect(focusedKey()).toBe('top')
  })

  it('ArrowLeft with no enabled ancestor does nothing', async () => {
    const w = render({
      items: [{ id: 'p', label: 'P', disabled: true, children: [{ id: 'c', label: 'C' }] }],
      expanded: new Set(['p']),
    })
    await press(w, 'ArrowLeft', 'c')
    expect(focusedKey()).toBe('c')
  })

  it('ArrowRight on an open item moves to its first enabled child', async () => {
    const w = render({
      items: [
        {
          id: 'p',
          label: 'P',
          children: [{ id: 'c1', label: 'C1', disabled: true }, { id: 'c2', label: 'C2' }],
        },
      ],
      expanded: new Set(['p']),
    })
    await press(w, 'ArrowRight', 'p')
    expect(focusedKey()).toBe('c2')
  })

  it('a focusin on a disabled row does not become the keyboard origin', async () => {
    const w = render({ items: list })
    row(w, 'c').element.focus()
    await w.vm.$nextTick()
    expect(tabbable(w)).toEqual(['c'])
    row(w, 'b').element.focus() // disabled: the tab stop stays on c, never falling back to the first row
    await w.vm.$nextTick()
    expect(tabbable(w)).toEqual(['c'])
  })
})
