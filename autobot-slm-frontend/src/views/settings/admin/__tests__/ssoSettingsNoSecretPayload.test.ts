// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * SSOSettings (#22630): credentials live only on the Secrets page, so the
 * provider create and update payloads never carry a secret value.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import SSOSettings from '../SSOSettings.vue'

const sso = {
  listProviders: vi.fn(),
  getProvidersHealth: vi.fn(),
  createProvider: vi.fn(),
  updateProvider: vi.fn(),
}
vi.mock('@/composables/useSsoApi', () => ({ useSsoApi: () => sso }))
vi.mock('@/composables/useSecretsApi', () => ({
  useSecretsApi: () => ({ listSecrets: vi.fn().mockResolvedValue([]) }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const provider = {
  id: 'p1',
  name: 'Okta',
  provider_type: 'oidc',
  is_active: true,
  allow_user_creation: false,
  default_role: 'user',
  config: { client_id: 'abc' },
}

function mountSettings() {
  return mount(SSOSettings, {
    global: {
      plugins: [i18n],
      stubs: {
        BaseModal: { template: '<div><slot /><slot name="actions" /></div>' },
        'router-link': { template: '<a><slot /></a>' },
      },
    },
  })
}

function button(wrapper: ReturnType<typeof mountSettings>, label: string) {
  return wrapper.findAll('button').find((b) => b.text().includes(label))!
}

function expectNoSecret(payload: unknown): void {
  const text = JSON.stringify(payload)
  expect(text).not.toContain('client_secret')
  expect(text).not.toContain('bind_password')
}

describe('SSOSettings payloads carry no secret', () => {
  beforeEach(() => {
    Object.values(sso).forEach((m) => m.mockReset())
    sso.listProviders.mockResolvedValue({ providers: [provider], total: 1 })
    sso.getProvidersHealth.mockResolvedValue([])
    sso.createProvider.mockResolvedValue(provider)
    sso.updateProvider.mockResolvedValue(provider)
  })

  it('update payload has no client_secret or bind_password', async () => {
    const wrapper = mountSettings()
    await flushPromises()
    await button(wrapper, en.settings.admin.sSOSettings.edit).trigger('click')
    await button(wrapper, en.settings.admin.sSOSettings.updateProvider).trigger('click')
    await flushPromises()
    expect(sso.updateProvider).toHaveBeenCalledTimes(1)
    expectNoSecret(sso.updateProvider.mock.calls[0][1])
  })

  it('create payload has no client_secret or bind_password', async () => {
    const wrapper = mountSettings()
    await flushPromises()
    await button(wrapper, en.settings.admin.sSOSettings.addProvider).trigger('click')
    await wrapper.find('[data-testid="sso-provider-name"]').setValue('New IdP')
    await button(wrapper, en.settings.admin.sSOSettings.createProvider).trigger('click')
    await flushPromises()
    expect(sso.createProvider).toHaveBeenCalledTimes(1)
    expectNoSecret(sso.createProvider.mock.calls[0][0])
  })
})
