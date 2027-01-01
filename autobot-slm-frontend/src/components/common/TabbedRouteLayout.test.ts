// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import TabbedRouteLayout from './TabbedRouteLayout.vue'

const push = vi.fn()
vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/x/b' }),
  useRouter: () => ({ push }),
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }))
vi.mock('@autobot/ui', () => ({
  Icon: { props: ['name'], template: '<svg :data-icon="name" />' },
  PollingPausedAlert: { template: '<div class="alert" />' },
}))

const tabs = [
  { id: 'a', label: 'A', path: '/x/a', icon: 'bolt' as const },
  { id: 'b', label: 'B', path: '/x/b', icon: 'bell' as const },
]

function build() {
  return mount(TabbedRouteLayout, {
    props: { title: 'T', tabsLabel: 'Sections', tabs, defaultTab: 'a', poller: {} as never },
    slots: { 'tab-badge': '<i class="badge" />' },
    global: { stubs: { 'router-view': true } },
  })
}

describe('TabbedRouteLayout', () => {
  it('marks the tab matching the route selected and exposes the tablist label', () => {
    const w = build()
    const btns = w.findAll('[role="tab"]')
    expect(btns.map(b => b.attributes('aria-selected'))).toEqual(['false', 'true'])
    expect(w.find('[role="tablist"]').attributes('aria-label')).toBe('Sections')
    expect(w.findAll('.badge')).toHaveLength(2)
    expect(btns.map(b => b.get('svg').attributes('data-icon'))).toEqual(['bolt', 'bell'])
  })

  it('navigates on tab click', async () => {
    await build().findAll('[role="tab"]')[0].trigger('click')
    expect(push).toHaveBeenCalledWith('/x/a')
  })

  it('renders the secondary form when nested: no second heading or page shell, tabs and content kept', () => {
    const w = mount(TabbedRouteLayout, {
      props: { title: 'T', tabsLabel: 'Sections', tabs, defaultTab: 'a', poller: {} as never, nested: true },
      slots: { 'header-end': '<span class="end" />' },
      global: { stubs: { 'router-view': { template: '<div class="view" />' } } },
    })
    expect(w.find('h1').exists()).toBe(false)
    expect(w.find('.h-full').exists()).toBe(false)
    expect(w.findAll('[role="tab"]')).toHaveLength(2)
    expect(w.find('.end').exists()).toBe(true)
    expect(w.find('.view').exists()).toBe(true)
  })
})
