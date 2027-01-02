// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** The list of AutoBot users says how many stored users it could not show. */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import UserManagementSettings from './UserManagementSettings.vue'
import en from '@/locales/en.json'

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ token: 'test-token', isAdmin: true, isAuthenticated: true, user: { username: 'ops' }, logout: vi.fn() }),
}))

const getAutobotUsers = vi.hoisted(() => vi.fn())
vi.mock('@/composables/useSlmUserApi', () => ({
  useSlmUserApi: () => ({
    getSlmUsers: vi.fn(async () => ({ users: [] })),
    getAutobotUsers,
    getTeams: vi.fn(async () => ({ teams: [] })),
  }),
}))
vi.mock('@/composables/useSsoApi', () => ({
  useSsoApi: () => ({ listProviders: vi.fn(async () => ({ providers: [] })) }),
}))
vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function usersTab(unreadable: number): Promise<string> {
  getAutobotUsers.mockResolvedValue({
    users: [{ id: 'u1', username: 'readable', email: 'readable@example.test', roles: [], is_active: true, last_login_at: null }],
    total: 1 + unreadable, limit: 100, offset: 0, unreadable,
  })
  const wrapper = mount(UserManagementSettings, {
    global: { plugins: [i18n], stubs: { PasswordChangeForm: true, PersonPushFailuresAlert: true } },
  })
  await flushPromises()
  const tab = wrapper.findAll('nav button').find((button) => button.text() === 'AutoBot Users')
  await tab!.trigger('click')
  return wrapper.text()
}

describe('UserManagementSettings, AutoBot users that cannot be read', () => {
  beforeEach(() => getAutobotUsers.mockReset())

  it('shows the others and says how many are missing', async () => {
    const text = await usersTab(2)
    expect(text).toContain('readable@example.test')
    expect(text).toContain('2 users are not listed because their stored records cannot be read.')
  })

  it('says nothing when every user was read', async () => {
    expect(await usersTab(0)).not.toContain('not listed')
  })
})
