// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21909: the Secrets page shows the sections other packages add, and knows none of them by name.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import type { LocationQuery } from 'vue-router'
import en from '@/i18n/locales/en.json'
import type { SecretsSection } from '@/utils/secretsSections'

const state = vi.hoisted(() => ({
  route: { name: 'secrets-manager', query: {} as Record<string, string> },
  user: { isAdmin: false },
  sections: [] as unknown[],
  offer: null as Record<string, string> | null,
}))

vi.mock('vue-router', async () => {
  const { reactive } = await import('vue')
  state.route = reactive(state.route)
  return { useRoute: () => state.route }
})
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => state.user }))
vi.mock('@/utils/secretsSections', () => ({ DUPLICATES_VIEW: 'duplicates', secretsSections: () => state.sections }))

import SecretsView from '../SecretsView.vue'

const messages = { en: { ...en, madeUp: { tab: 'Made up' } } }
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages })
const setups = vi.fn()

/** A section of a package that does not exist. */
const madeUp: SecretsSection = {
  id: 'made-up',
  labelKey: 'madeUp.tab',
  component: { props: ['thing'], setup: () => setups(), template: '<div data-testid="made-up">{{ thing }}</div>' },
  props: (query: LocationQuery) => ({ thing: query.thing }),
  tabQuery: () => state.offer,
}

function mountView() {
  return mount(SecretsView, {
    global: {
      plugins: [i18n],
      stubs: {
        Icon: true,
        RouterLink: {
          props: ['to', 'activeClass', 'ariaCurrentValue'],
          template: '<a :data-to="JSON.stringify(to)" :data-active-class="activeClass" :data-current="ariaCurrentValue"><slot /></a>',
        },
        RouterView: { template: '<div data-testid="manager" />' },
        DuplicateSecrets: { template: '<div data-testid="duplicates" />' },
      },
    },
  })
}

type View = ReturnType<typeof mountView>
const shown = (wrapper: View) =>
  ['manager', 'duplicates', 'made-up', 'section-unavailable'].filter((id) => wrapper.find(`[data-testid="${id}"]`).exists())
const tab = (wrapper: View) => wrapper.findAll('.secrets-tab').find((link) => link.text() === 'Made up')
const managerTab = (wrapper: View) => wrapper.findAll('.secrets-tab')[0]

describe('SecretsView.vue sections of other packages', () => {
  beforeEach(() => {
    state.route.name = 'secrets-manager'
    state.route.query = {}
    state.user = { isAdmin: false }
    state.sections = [madeUp]
    state.offer = null
    setups.mockClear()
  })

  it('shows the credentials, one tab and no notice when no package adds a section', () => {
    state.sections = []
    const wrapper = mountView()
    expect(shown(wrapper)).toEqual(['manager'])
    expect(wrapper.findAll('.secrets-tab')).toHaveLength(1)
    expect(managerTab(wrapper).attributes('data-current')).toBe('page')
  })

  it.each([[[]], [[madeUp]]])('says so when the address names a section it does not have', (sections) => {
    state.sections = sections
    state.route.query = { view: 'gone' }
    const wrapper = mountView()
    expect(shown(wrapper)).toEqual(['section-unavailable'])
    expect(wrapper.text()).toContain(en.views.secrets.sectionUnavailable)
    expect(wrapper.get('[data-testid="section-unavailable"] a').attributes('data-to')).toBe('{"name":"secrets-manager"}')
  })

  it('opens a section with the props it reads from the address, to a non-admin too', () => {
    state.route.query = { view: 'made-up', thing: 't1' }
    const wrapper = mountView()
    expect(shown(wrapper)).toEqual(['made-up'])
    expect(wrapper.get('[data-testid="made-up"]').text()).toBe('t1')
    expect(tab(wrapper)?.classes()).toContain('secrets-tab--active')
    expect(tab(wrapper)?.attributes('data-current')).toBe('page')
    expect(managerTab(wrapper).attributes()).toMatchObject({ 'data-active-class': '', 'data-current': 'false' })
  })

  it('makes a new instance when the address leads to something else in the section', async () => {
    state.route.query = { view: 'made-up', thing: 't1' }
    const wrapper = mountView()
    state.route.query = { view: 'made-up', thing: 't2' }
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[data-testid="made-up"]').text()).toBe('t2')
    expect(setups).toHaveBeenCalledTimes(2)
  })

  it('offers a tab only while the section has something to offer', () => {
    expect(tab(mountView())).toBeUndefined()
    state.offer = { thing: 't3' }
    const wrapper = mountView()
    const to = { name: 'secrets-manager', query: { thing: 't3', view: 'made-up' } }
    expect(tab(wrapper)?.attributes('data-to')).toBe(JSON.stringify(to))
    expect(tab(wrapper)?.attributes('data-current')).toBe('false')
    expect(shown(wrapper)).toEqual(['manager'])
  })

  it('leaves the other pages under /secrets alone', () => {
    state.user = { isAdmin: true }
    state.route.name = 'secrets-audit-log'
    state.route.query = { view: 'made-up' }
    expect(shown(mountView())).toEqual(['manager'])
  })
})
