// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #24383: tabs that lead to calls only an administrator may make are not offered to anybody else, and an
// administrator still sees them all. The preference panels it covered left for the admin console (#17813).

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount } from '@vue/test-utils'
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
