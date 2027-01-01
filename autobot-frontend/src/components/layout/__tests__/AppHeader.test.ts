// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AppHeader (#18240): the brand is the kit mark linking Home, the Plugins icon
 * and the SLM text link are gone, Platform admin is a gated external shield,
 * and every icon carries an accessible name and a tooltip.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import en from '@/i18n/locales/en.json'
import AppHeader from '../AppHeader.vue'
import Icon from '@/components/ui/Icon.vue'
import { useSystemStatus } from '@/composables/useSystemStatus'
import { SYSTEM_STATUS_KEY } from '@/composables/systemStatusContext'
import { useUiMode } from '@/composables/useUiMode'
import { useUserStore } from '@/stores/useUserStore'
import { getSLMAdminUrl } from '@/config/ssot-config'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const stub = { template: '<div />' }
const router = createRouter({
  history: createMemoryHistory(),
  routes: ['/home', '/chat', '/knowledge', '/analytics', '/automation', '/secrets', '/preferences', '/about'].map(
    (path) => ({ path, component: stub }),
  ),
})

async function mountHeader(role: 'admin' | 'superadmin' | 'operator' | 'user'): Promise<VueWrapper> {
  setActivePinia(createPinia())
  const user = useUserStore()
  user.currentUser = { id: '1', username: 'jane', role } as never
  await router.push('/home')
  await router.isReady()
  return mount(AppHeader, {
    attachTo: document.body,
    global: { plugins: [i18n, router], provide: { [SYSTEM_STATUS_KEY as symbol]: useSystemStatus() } },
  })
}

beforeEach(() => {
  document.body.innerHTML = ''
  localStorage.clear()
  useUiMode().setMode('full')
})

describe('AppHeader brand', () => {
  it('is the kit mark linking Home, named by i18n, with an aria-hidden health dot', async () => {
    const wrapper = await mountHeader('admin')
    const brand = wrapper.get('[data-testid="app-brand"]')
    expect(brand.attributes('href')).toBe('/home')
    expect(brand.attributes('aria-label')).toBe(en.nav.homeAria)
    expect(brand.find('.aui-brand-mark').exists()).toBe(true)
    expect(wrapper.get('[data-testid="health-dot"]').attributes('aria-hidden')).toBe('true')
  })
})

describe('AppHeader icon cluster', () => {
  it('has no Plugins icon and no SLM text link', async () => {
    const wrapper = await mountHeader('admin')
    expect(wrapper.find('a[href="/plugins"]').exists()).toBe(false)
    expect(wrapper.text()).not.toMatch(/Plugins/)
    expect(wrapper.text()).not.toMatch(/SLM Admin/)
  })

  it('shows the Platform admin shield to an admin, opening a new tab safely', async () => {
    const wrapper = await mountHeader('admin')
    const shield = wrapper.get(`a[aria-label="${en.nav.platformAdminAria}"]`)
    expect(shield.attributes('href')).toBe(getSLMAdminUrl())
    expect(shield.attributes('target')).toBe('_blank')
    expect(shield.attributes('rel')).toContain('noopener')
  })

  it('shows the shield to a superadmin, who holds the admin role too', async () => {
    const wrapper = await mountHeader('superadmin')
    expect(wrapper.find(`a[aria-label="${en.nav.platformAdminAria}"]`).exists()).toBe(true)
  })

  it.each(['operator', 'user'] as const)('hides the shield from %s: the SLM is admin only (#20631)', async (role) => {
    const wrapper = await mountHeader(role)
    expect(useUserStore().hasServiceManagement).toBe(role === 'operator')
    expect(wrapper.find(`a[aria-label="${en.nav.platformAdminAria}"]`).exists()).toBe(false)
  })

  it('gives every icon an aria-label and a tooltip, described by it only where the tip adds to the name', async () => {
    const wrapper = await mountHeader('admin')
    const controls = wrapper.get('[data-testid="nav-icon-cluster"]').findAll('a, button')
    expect(controls.length).toBeGreaterThanOrEqual(4)
    for (const control of controls) {
      const name = control.attributes('aria-label') ?? control.text()
      expect(name.length, 'accessible name').toBeGreaterThan(0)
      const describedby = control.attributes('aria-describedby')
      if (name === en.nav.preferences) {
        expect(describedby, 'tip repeats the name').toBeUndefined() // not read twice
        continue
      }
      const tip = document.getElementById(describedby ?? '')
      expect(tip?.getAttribute('role')).toBe('tooltip')
      expect(tip?.textContent?.trim().length).toBeGreaterThan(0)
    }
  })

  it('marks advanced icons .adv so Minimal hides them, and keeps Preferences', async () => {
    const wrapper = await mountHeader('admin')
    const adv = wrapper.findAll('[data-testid="nav-icon-cluster"] .adv')
    expect(adv.length).toBe(2)
    const prefs = wrapper.get(`a[aria-label="${en.nav.preferences}"]`)
    expect(prefs.element.closest('.adv')).toBeNull()
  })
})

describe('AppHeader links', () => {
  it('lists the primary links; Automation lives in the More menu, not on the rail', async () => {
    const wrapper = await mountHeader('admin')
    const rail = wrapper.findAll('[data-nav-item]').map((a) => a.attributes('href'))
    expect(rail).toEqual(expect.arrayContaining(['/home', '/chat', '/knowledge', '/analytics']))
    expect(rail).not.toContain('/automation')
    expect(wrapper.find(`button[aria-label="${en.nav.moreItems}"]`).exists()).toBe(true)
  })

  it('drops advanced links in Minimal mode', async () => {
    useUiMode().setMode('minimal')
    const wrapper = await mountHeader('admin')
    const rail = wrapper.findAll('[data-nav-item]').map((a) => a.attributes('href'))
    expect(rail).not.toContain('/analytics')
    expect(wrapper.find(`button[aria-label="${en.nav.moreItems}"]`).exists()).toBe(false)
  })

  it('marks the active link with aria-current', async () => {
    const wrapper = await mountHeader('admin')
    expect(wrapper.get('[data-nav-item][href="/home"]').attributes('aria-current')).toBe('page')
    expect(wrapper.get('[data-nav-item][href="/chat"]').attributes('aria-current')).toBeUndefined()
  })
})

describe('AppHeader Minimal note (#22098)', () => {
  async function showAll(phone: boolean) {
    useUiMode().setMode('minimal')
    const wrapper = await mountHeader('admin')
    const toggle = wrapper.get('[data-testid="ui-mode-toggle"]')
    // In a browser an element that is not displayed takes no focus; jsdom applies no stylesheet, so say it here.
    if (phone) vi.spyOn(toggle.element as HTMLElement, 'focus').mockImplementation(() => undefined)
    const showAllButton = wrapper.get('[data-testid="minimal-note"] button')
    ;(showAllButton.element as HTMLElement).focus()
    expect(document.activeElement).toBe(showAllButton.element)
    await showAllButton.trigger('click')
    expect(useUiMode().uiMode.value).toBe('full')
    return { wrapper, toggle }
  }

  it('moves focus from its button to the mode toggle, which stays visible', async () => {
    const { toggle } = await showAll(false)
    expect(document.activeElement).toBe(toggle.element)
  })

  it('moves focus to the menu button where the toggle is not displayed', async () => {
    const { wrapper } = await showAll(true)
    expect(document.activeElement).toBe(wrapper.get('[aria-controls="mobile-nav"]').element)
  })
})

describe('AppHeader menu button (#12729)', () => {
  it('swaps the menu icon for the close icon while the mobile menu is open', async () => {
    const wrapper = await mountHeader('admin')
    const button = wrapper.get('[aria-controls="mobile-nav"]')
    const icon = () => wrapper.get('[aria-controls="mobile-nav"]').findComponent(Icon).props('name')
    expect(icon()).toBe('bars')
    await button.trigger('click')
    expect(icon()).toBe('times')
    await button.trigger('click')
    expect(icon()).toBe('bars')
  })
})
