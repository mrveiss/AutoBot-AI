// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #22216: organizations and teams are tabs of the user administration, for platform admins only.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseTabs } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const { rawRequest, user } = vi.hoisted(() => ({ rawRequest: vi.fn(), user: { isAdmin: true, currentUser: { username: 'ada' } } }))
vi.mock('@/utils/ApiClient', () => ({ default: { rawRequest, call: vi.fn() } }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => user }))
vi.mock('@/components/admin/OrganizationsPanel.vue', () => ({
  default: { name: 'OrganizationsPanel', props: ['changes'], template: '<p>organizations panel</p>' },
}))
vi.mock('@/components/admin/TeamsPanel.vue', () => ({ default: { template: '<p>teams panel</p>' } }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: () => {}, info: () => {}, warn: () => {}, error: () => {} }),
}))

import OrganizationsPanel from '@/components/admin/OrganizationsPanel.vue'
import AdminUsersView from '../AdminUsersView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
let wrapper: VueWrapper

async function open() {
  wrapper = mount(AdminUsersView, { global: { plugins: [i18n], stubs: { teleport: true } } })
  await flushPromises()
}
const labels = () => wrapper.findAll('[role="tab"]').map((tab) => tab.text())

describe('AdminUsersView tabs', () => {
  beforeEach(() => {
    user.isAdmin = true
    rawRequest.mockImplementation(async () => new Response(JSON.stringify({ users: [], total: 0 }), { status: 200 }))
  })
  afterEach(() => wrapper.unmount())

  it('opens on the users, and shows the other two when they are chosen', async () => {
    const { users, organizations, teams } = en.adminUsers.tabs
    await open()
    expect(labels()).toEqual([users, organizations, teams])
    expect(wrapper.text()).toContain(en.adminUsers.empty)
    expect(wrapper.text()).toContain(en.adminUsers.addUser)

    for (const [tab, text] of [['organizations', 'organizations panel'], ['teams', 'teams panel']]) {
      wrapper.findComponent(BaseTabs).vm.$emit('update:modelValue', tab)
      await flushPromises()
      expect(wrapper.text()).toContain(text)
      expect(wrapper.text()).not.toContain(en.adminUsers.addUser)
    }
  })

  it('hands the organizations panel the same changes after another tab was shown', async () => {
    await open()
    const show = async (tab: string) => {
      wrapper.findComponent(BaseTabs).vm.$emit('update:modelValue', tab)
      await flushPromises()
    }
    await show('organizations')
    const first = wrapper.findComponent(OrganizationsPanel).props('changes')
    await show('teams')
    await show('organizations')
    expect(first).toBeTruthy()
    expect(wrapper.findComponent(OrganizationsPanel).props('changes')).toBe(first)
  })

  it('offers only the users to somebody who is not a platform admin', async () => {
    user.isAdmin = false
    await open()
    expect(labels()).toEqual([en.adminUsers.tabs.users])
  })

  it('shows what the server said when the users cannot be read', async () => {
    rawRequest.mockImplementation(async () => new Response(JSON.stringify({ detail: 'Not now' }), { status: 503 }))
    await open()
    expect(wrapper.get('.error-banner').text()).toContain('Not now')
  })
})
