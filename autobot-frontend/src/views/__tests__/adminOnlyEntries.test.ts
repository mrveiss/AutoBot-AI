// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #24383: tabs, preference sections and the API key wizard that lead to calls only an administrator
// may make are not offered to anybody else, and an administrator still sees them all.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { shallowMount, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { setActivePinia, createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import en from '@/i18n/locales/en.json'

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: vi.fn().mockResolvedValue([]) }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn(), debug: vi.fn() }),
}))

import { useUserStore, type UserProfile } from '@/stores/useUserStore'
import AnalyticsView from '../AnalyticsView.vue'
import SettingsView from '../SettingsView.vue'
import ApiKeySetupWizard from '@/components/settings/ApiKeySetupWizard.vue'
import ConnectionSettingsPanel from '@/components/desktop/ConnectionSettingsPanel.vue'

const ADMIN_TABS = ['codebase', 'bi', 'security', 'audit', 'errors', 'dev-tools'].map((tab) => `/analytics/${tab}`)
const OPEN_TABS = ['usage', 'operations', 'benchmark', 'diagnostics'].map((tab) => `/analytics/${tab}`)

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const view = { render: () => null }
const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:any(.*)*', component: view }] })

function signIn(role: UserProfile['role']): void {
  const user = { id: 'u', username: 'u', displayName: 'U', role } as UserProfile
  useUserStore().login(user, { token: 't', expiresIn: 600 })
}

function analyticsTabs(): string[] {
  const wrapper = mount(AnalyticsView, {
    global: {
      plugins: [i18n, router],
      stubs: { 'router-view': true, 'router-link': { props: ['to'], template: '<a :data-to="to"><slot /></a>' } },
    },
  })
  // Read before the overflow measurement runs: every tab is still in the row.
  return wrapper.findAll('a[data-to]').map((link) => link.attributes('data-to') as string)
}

const preferences = () => shallowMount(SettingsView, { global: { plugins: [i18n, router] } })
const tabTexts = (wrapper: ReturnType<typeof preferences>) => wrapper.findAll('.settings-tab').map((b) => b.text())

async function open(wrapper: ReturnType<typeof preferences>, label: string): Promise<void> {
  await wrapper.findAll('.settings-tab').find((b) => b.text().includes(label))!.trigger('click')
}

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
})

describe('the analytics tabs (#24383)', () => {
  it('offer an ordinary user only the tabs that answer them', () => {
    signIn('user')
    expect(analyticsTabs().sort()).toEqual([...OPEN_TABS].sort())
  })

  it('offer an administrator every tab', () => {
    signIn('admin')
    expect(analyticsTabs().sort()).toEqual([...ADMIN_TABS, ...OPEN_TABS].sort())
  })
})

describe('the preferences (#24383)', () => {
  it('offer an ordinary user no Telegram section and no API key wizard', async () => {
    signIn('user')
    const wrapper = preferences()
    expect(tabTexts(wrapper).join()).not.toContain(en.settings.telegram)
    await open(wrapper, en.settings.apiKeys.stepKeys)
    expect(wrapper.text()).not.toContain(en.settings.apiKeys.configureKeysDescription)
    expect(wrapper.find('.open-wizard-btn').exists()).toBe(false)
    expect(wrapper.findComponent(ApiKeySetupWizard).exists()).toBe(false)
  })

  it('keep the reachability test for an ordinary user, without the connection settings', async () => {
    signIn('user')
    const wrapper = preferences()
    await open(wrapper, en.settings.connection.title)
    expect(wrapper.find('[data-testid="test-backend-connection"]').exists()).toBe(true)
    expect(wrapper.findComponent(ConnectionSettingsPanel).exists()).toBe(false)
  })

  it('offer an administrator all of them', async () => {
    signIn('admin')
    const wrapper = preferences()
    expect(tabTexts(wrapper).join()).toContain(en.settings.telegram)
    await open(wrapper, en.settings.apiKeys.stepKeys)
    expect(wrapper.find('.open-wizard-btn').exists()).toBe(true)
    expect(wrapper.text()).toContain(en.settings.apiKeys.configureKeysDescription)
    await open(wrapper, en.settings.connection.title)
    expect(wrapper.findComponent(ConnectionSettingsPanel).exists()).toBe(true)
  })
})
