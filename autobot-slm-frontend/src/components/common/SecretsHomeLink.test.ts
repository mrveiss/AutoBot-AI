// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** SecretsHomeLink and the SecretsSettings ?key= deep link (#22630). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'

const listSecrets = vi.fn()
vi.mock('@/composables/useSecretsApi', () => ({
  useSecretsApi: () => ({
    listSecrets: (...a: unknown[]) => listSecrets(...a),
    getDependentRolesMapping: vi.fn().mockResolvedValue({ mapping: {} }),
  }),
}))
const route = { query: {} as Record<string, string> }
vi.mock('vue-router', () => ({ useRoute: () => route }))

import SecretsHomeLink from './SecretsHomeLink.vue'
import SecretsSettings from '@/views/settings/admin/SecretsSettings.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const RouterLinkStub = { props: ['to'], template: '<a class="rl"><slot /></a>' }
const global = { plugins: [i18n], stubs: { 'router-link': RouterLinkStub } }

describe('SecretsHomeLink (#22630)', () => {
  beforeEach(() => {
    listSecrets.mockReset()
    route.query = {}
  })

  it('shows configured status and a link, never an input', async () => {
    listSecrets.mockResolvedValue([{ key: 'sso:provider:p1:client_secret' }])
    const w = mount(SecretsHomeLink, {
      props: { label: 'Client Secret', secretKey: 'sso:provider:p1:client_secret' },  // pragma: allowlist secret
      global,
    })
    await flushPromises()
    expect(w.text()).toContain('Configured.')
    expect(w.find('input').exists()).toBe(false)
    expect(w.findComponent(RouterLinkStub).props('to')).toEqual({
      name: 'settings-admin-secrets',
      query: { key: 'sso:provider:p1:client_secret' },
    })
  })

  it('asks to save first when the record has no key yet', async () => {
    const w = mount(SecretsHomeLink, { props: { label: 'x', secretKey: null }, global })
    await flushPromises()
    expect(listSecrets).not.toHaveBeenCalled()
    expect(w.text()).toContain('Save the provider first')
  })

  it('SecretsSettings opens the add form for a requested missing key', async () => {
    listSecrets.mockResolvedValue([])
    route.query = { key: 'sso:provider:p2:client_secret' }
    const w = mount(SecretsSettings, { global })
    await flushPromises()
    const inputs = w.findAll('input').map((i) => (i.element as HTMLInputElement).value)
    expect(inputs).toContain('sso:provider:p2:client_secret')
  })

  it('SecretsSettings groups sso and llm provider keys under their categories (#22661)', async () => {
    route.query = {}
    listSecrets.mockResolvedValue([
      { id: '1', key: 'sso:provider:p1:client_secret', category: 'system' },  // pragma: allowlist secret
      { id: '2', key: 'llm:provider:openai:api_key', category: 'system' },  // pragma: allowlist secret
    ])
    const w = mount(SecretsSettings, { global })
    await flushPromises()
    const badges = w.findAll('span.rounded-full').map((b) => b.text())
    expect(badges).toEqual(['SSO', 'LLM'])
  })
})
