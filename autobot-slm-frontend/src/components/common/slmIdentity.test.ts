// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #24116: what sets the SLM apart (the stripe and the badge) and the border of its status pills read
 * their tokens. Vitest does not lay out Tailwind, so the classes and the stylesheet are read, and the
 * values come from the theme blocks of slm-scheme.css.
 */

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import en from '@/locales/en.json'
import Sidebar from './Sidebar.vue'

vi.mock('@autobot/ui', () => ({
  // The real one renders its content in the element that `describedby` names.
  BaseTooltip: defineComponent({
    setup: (_props, { slots }) => () =>
      h('span', [slots.default?.({ describedby: 'tip' }), h('span', { id: 'tip', role: 'tooltip' }, slots.content?.())]),
  }),
  BrandMark: defineComponent({ setup: () => () => h('span') }),
  usePollingJob: () => ({ start: vi.fn() }),
  useAnnounce: () => ({ announce: vi.fn() }),
  useFocusTrap: () => ({}),
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/components/common/LanguageSwitcher.vue', () => ({
  default: defineComponent({ setup: () => () => h('span') }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/fleet' }),
  useRouter: () => ({ push: vi.fn() }),
}))
vi.mock('@/stores/fleet', () => ({
  useFleetStore: () => ({ overallHealth: 'healthy', fleetSummary: {} }),
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ isAuthenticated: false, isAdmin: true, logout: vi.fn() }) }))
vi.mock('@/composables/useCodeSync', () => ({
  useCodeSync: () => ({ outdatedCount: { value: 0 }, fetchStatus: vi.fn() }),
}))
vi.mock('@/composables/useSystemUpdates', () => ({
  useSystemUpdates: () => ({ updateCount: { value: 0 }, fetchSummary: vi.fn() }),
}))
vi.mock('@/composables/useSlmTheme', () => ({
  useSlmTheme: () => ({ isContrast: { value: false }, toggleContrast: vi.fn() }),
}))

const source = (path: string) => readFileSync(resolve(__dirname, path), 'utf-8')
const SCHEME = source('../../assets/styles/slm-scheme.css')

/** What the block of *theme* gives *token*. */
function themeValue(theme: string, token: string): string | undefined {
  const block = new RegExp(`\\[data-theme='${theme}'\\]\\s*\\{([^}]*)\\}`).exec(SCHEME)?.[1] ?? ''
  return new RegExp(`${token}:\\s*([^;]+);`).exec(block)?.[1].trim()
}

const english = (key: string): string =>
  key.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown>)[part], en) as string

const RouterLink = { props: ['to'], template: '<a :href="to"><slot /></a>' }

describe('the SLM badge', () => {
  const wrapper = mount(Sidebar, { global: { mocks: { $t: english }, stubs: { RouterLink } } })
  const link = wrapper.get('a')

  it('is painted from its own tokens', () => {
    const badge = link.get('[data-testid="slm-badge"]')
    expect(badge.text()).toBe('SLM')
    expect(badge.classes()).toEqual(expect.arrayContaining(['bg-(--slm-badge-bg)', 'text-(--slm-badge-fg)']))
  })

  it('is explained on the link, which the keyboard and a screen reader reach', () => {
    expect(link.attributes('href')).toBe('/fleet')
    expect(link.attributes('aria-describedby')).toBe('tip')
    expect(wrapper.get('#tip').text()).toBe(en.common.sidebar.slmBadgeExplained)
  })
})

describe('the SLM stripe', () => {
  it('is the first thing of the signed-in shell, painted from its token and silent', () => {
    const shell = source('../../App.vue').split('<!-- Authenticated pages')[1]
    const [stripe] = /<div [^>]*--slm-stripe[^>]*>/.exec(shell) ?? []
    const classes = /class="([^"]*)"/.exec(stripe ?? '')?.[1].split(' ')
    expect(classes).toEqual(expect.arrayContaining(['h-1', 'shrink-0', 'bg-(--slm-stripe)']))
    expect(stripe).toContain('aria-hidden="true"')
    expect(shell.indexOf('--slm-stripe')).toBeLessThan(shell.indexOf('<Sidebar'))
  })
})

describe('the border of a status pill', () => {
  it('comes from the theme for every element with a pill fill, by one rule', () => {
    const rules = [...source('../../assets/styles/main.css').matchAll(/([^{}]*)\{\s*border: var\(--pill-b\);\s*\}/g)]
    expect(rules).toHaveLength(1)
    // The whole selector: one more exception, or a class name less, would leave pills without a border.
    expect(rules[0][1].trim()).toBe(
      ":is([class^='bg-autobot-pill-'], [class*=' bg-autobot-pill-'], " +
        ".status-badge, .source-badge, .role-badge, .health-badge):not([class*='border'])",
    )
  })

  it('is drawn in Contrast and Mono', () => {
    expect(themeValue('contrast', '--pill-b')).toBe('1.5px solid #000000')
    expect(themeValue('mono', '--pill-b')).toBe('1px solid #D4D4D8')
  })
})
