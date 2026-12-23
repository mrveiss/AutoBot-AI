// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * UserManagementSettings (#23216, #22630): the SSO tab no longer carries a
 * second provider-create form. It links to the canonical SSO page, so no
 * client_secret input exists here and no provider payload leaves this view.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import UserManagementSettings from '../UserManagementSettings.vue'

const sso = {
  listProviders: vi.fn(async () => ({ providers: [] })),
  createProvider: vi.fn(),
  updateProvider: vi.fn(),
  deleteProvider: vi.fn(),
  testProvider: vi.fn(),
}
vi.mock('@/composables/useSsoApi', () => ({ useSsoApi: () => sso }))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ token: 't', isAdmin: true, isAuthenticated: true, user: { username: 'ops' }, logout: vi.fn() }),
}))
vi.mock('@/composables/useSlmUserApi', () => ({
  useSlmUserApi: () => ({ listUsers: vi.fn(async () => []), listTeams: vi.fn(async () => []) }),
}))
vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

async function openSsoTab() {
  const wrapper = mount(UserManagementSettings, {
    global: {
      plugins: [i18n],
      stubs: {
        PasswordChangeForm: true,
        BaseModal: { template: '<div><slot /><slot name="actions" /></div>' },
        'router-link': { props: ['to'], template: '<a :data-to="JSON.stringify(to)"><slot /></a>' },
      },
    },
  })
  await flushPromises()
  const tab = wrapper.findAll('button').find((b) => b.text().includes('SSO'))!
  await tab.trigger('click')
  await flushPromises()
  return wrapper
}

describe('UserManagementSettings SSO tab (#23216)', () => {
  it('has no client_secret field or provider-create form', async () => {
    const wrapper = await openSsoTab()
    expect(wrapper.html()).not.toContain('client_secret')
    expect(readFileSync(resolve(__dirname, '../UserManagementSettings.vue'), 'utf-8')).not.toContain('client_secret')
  })

  it('links to the canonical SSO settings route instead of a create form', async () => {
    const wrapper = await openSsoTab()
    const link = wrapper.find('[data-testid="manage-sso-providers-link"]')
    expect(link.exists()).toBe(true)
    expect(link.attributes('data-to')).toBe(JSON.stringify({ name: 'settings-admin-sso' }))
  })

  it('never posts a provider payload from this view', async () => {
    await openSsoTab()
    expect(sso.createProvider).not.toHaveBeenCalled()
    expect(sso.updateProvider).not.toHaveBeenCalled()
  })
})
