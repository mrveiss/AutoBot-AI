// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseTimeline (#14780): <ol>/<li> with <time datetime>, status tone, grouping, the details toggle
// (a button with aria-expanded) and v-model:expanded, slots, and the empty state.

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import BaseTimeline from '../BaseTimeline.vue'

const items = [
  { id: 'a', timestamp: '2026-01-02T09:00:00Z', status: 'success' as const },
  { id: 'b', timestamp: new Date('2026-01-02T08:00:00Z'), status: 'danger' as const },
  { id: 'c', timestamp: '2026-01-01T07:00:00Z' },
]
const formatTime = (ts: string | Date) => `T(${typeof ts === 'string' ? ts : ts.getTime()})`
const labels = { showDetails: 'Show', hideDetails: 'Hide' }

function render(props: Record<string, unknown> = {}, slots: Record<string, string> = {}) {
  return mount(BaseTimeline, { props: { items, label: 'Events', formatTime, ...props }, slots })
}

describe('BaseTimeline structure', () => {
  it('is an ordered list named by label with one li per item', () => {
    const w = render()
    expect(w.find('ol').attributes('aria-label')).toBe('Events')
    expect(w.findAll('li.aui-timeline__item')).toHaveLength(3)
  })

  it('renders <time datetime> using the app formatter, ISO for a Date', () => {
    const times = render().findAll('time')
    expect(times[0].attributes('datetime')).toBe('2026-01-02T09:00:00Z')
    expect(times[0].text()).toBe('T(2026-01-02T09:00:00Z)')
    expect(times[1].attributes('datetime')).toBe('2026-01-02T08:00:00.000Z')
  })

  it('tints each item by status, neutral by default', () => {
    const lis = render().findAll('li.aui-timeline__item')
    expect(lis[0].classes()).toContain('aui-timeline__item--success')
    expect(lis[1].classes()).toContain('aui-timeline__item--danger')
    expect(lis[2].classes()).toContain('aui-timeline__item--neutral')
  })

  it('title, body, marker and time slots fill the entry', () => {
    const w = render(
      {},
      {
        title: '<template #title="{ item }">Title {{ item.id }}</template>',
        body: '<template #body="{ item }">Body {{ item.id }}</template>',
        marker: '<template #marker>*</template>',
        time: '<template #time="{ item }"><span class="mine">{{ item.id }}</span></template>',
      },
    )
    expect(w.findAll('.aui-timeline__title')[1].text()).toBe('Title b')
    expect(w.findAll('.aui-timeline__body')[0].text()).toBe('Body a')
    expect(w.findAll('.aui-timeline__marker')[0].text()).toBe('*')
    expect(w.findAll('time')).toHaveLength(0)
    expect(w.findAll('.mine')).toHaveLength(3)
  })

  it('the item slot replaces the entry body and receives open and toggle', async () => {
    const w = render(
      { labels },
      {
        item: `<template #item="{ item, open, toggle }">
          <button class="pick" @click="toggle">{{ item.id }}{{ open }}</button></template>`,
      },
    )
    await w.findAll('.pick')[0].trigger('click')
    expect(w.emitted('update:expanded')![0][0]).toEqual(new Set(['a']))
    expect(w.find('time').exists()).toBe(false)
  })
})

describe('BaseTimeline grouping', () => {
  it('groups by day and the group-header slot renders them', () => {
    const w = render(
      { groupBy: (i: { id: string }) => (i.id === 'c' ? 'Jan 1' : 'Jan 2') },
      { 'group-header': '<template #group-header="{ group }">== {{ group }}</template>' },
    )
    expect(w.findAll('.aui-timeline__group').map((g) => g.text())).toEqual(['== Jan 2', '== Jan 1'])
    expect(w.findAll('li').map((l) => l.classes()[0])).toEqual([
      'aui-timeline__group', 'aui-timeline__item', 'aui-timeline__item', 'aui-timeline__group', 'aui-timeline__item',
    ])
  })
})

describe('BaseTimeline details toggle', () => {
  const details = { details: '<template #details="{ item }">More {{ item.id }}</template>' }

  it('is a button with aria-expanded and aria-controls, closed by default', () => {
    const w = render({ labels }, details)
    const button = w.findAll('button.aui-timeline__toggle')[0]
    expect(button.attributes('aria-expanded')).toBe('false')
    expect(button.text()).toBe('Show')
    expect(button.attributes('aria-controls')).toBeUndefined()
    expect(w.text()).not.toContain('More a')
  })

  it('opens on click, emits a new Set, and the panel is the aria-controls target', async () => {
    const w = render({ labels }, details)
    const button = w.findAll('button.aui-timeline__toggle')[0]
    await button.trigger('click')
    expect(w.emitted('update:expanded')![0][0]).toEqual(new Set(['a']))
    expect(button.attributes('aria-expanded')).toBe('true')
    expect(button.text()).toBe('Hide')
    expect(w.find(`[id="${button.attributes('aria-controls')}"]`).text()).toBe('More a')
  })

  it('honours v-model:expanded from the parent and closes again', async () => {
    const w = render({ labels, expanded: new Set(['b']) }, details)
    expect(w.text()).toContain('More b')
    await w.findAll('button.aui-timeline__toggle')[1].trigger('click')
    expect(w.emitted('update:expanded')![0][0]).toEqual(new Set())
  })

  it('has no toggle without a details slot', () => {
    expect(render({ labels }).find('button').exists()).toBe(false)
  })
})

describe('BaseTimeline empty and footer', () => {
  it('renders the empty slot instead of a list', () => {
    const w = render({ items: [] }, { empty: 'No events' })
    expect(w.find('ol').exists()).toBe(false)
    expect(w.text()).toBe('No events')
  })

  it('renders the footer slot after the list', () => {
    const w = render({}, { footer: 'Showing 3' })
    expect(w.find('.aui-timeline__footer').text()).toBe('Showing 3')
  })
})
