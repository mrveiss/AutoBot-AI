// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** SecretsHomeLink and the SecretsSettings ?key= deep link (#22630). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { reactive } from 'vue'
import en from '@/locales/en.json'

const listSecrets = vi.fn()
vi.mock('@/composables/useSecretsApi', () => ({
  useSecretsApi: () => ({
    listSecrets: (...a: unknown[]) => listSecrets(...a),
    getDependentRolesMapping: vi.fn().mockResolvedValue({ mapping: {} }),
  }),
}))
// Reactive, so reassigning route.query drives the component's watcher as a real router would.
const route = reactive({ query: {} as Record<string, string> })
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

  it('says status unavailable, not not-configured, when the list read fails', async () => {
    listSecrets.mockRejectedValue(new Error('down'))
    const w = mount(SecretsHomeLink, { props: { label: 'x', secretKey: 'k' }, global })
    await flushPromises()
    expect(w.text()).toContain('Status unavailable')
    expect(w.text()).not.toContain('Not configured')
    expect(w.findComponent(RouterLinkStub).exists()).toBe(true)
  })

  it('says not configured when the list is empty', async () => {
    listSecrets.mockResolvedValue([])
    const w = mount(SecretsHomeLink, { props: { label: 'x', secretKey: 'k' }, global })
    await flushPromises()
    expect(w.text()).toContain('Not configured.')
    expect(w.text()).not.toContain('Status unavailable')
  })

  it('says checking, never not-configured, until the list read settles', async () => {
    let settle: (v: unknown[]) => void = () => {}
    listSecrets.mockReturnValue(new Promise((res) => { settle = res }))
    const w = mount(SecretsHomeLink, { props: { label: 'x', secretKey: 'k' }, global })
    await flushPromises()
    expect(w.text()).toContain('Checking...')
    expect(w.text()).not.toContain('Not configured')
    settle([])
    await flushPromises()
    expect(w.text()).toContain('Not configured.')
  })

  it('SecretsSettings starts an empty draft when the requested key changes', async () => {
    listSecrets.mockResolvedValue([])
    route.query = { key: 'key-a' }
    const w = mount(SecretsSettings, { global })
    await flushPromises()
    const value = () => w.findAll('input').find((i) => i.attributes('type') === 'password')!
    await value().setValue('password-for-a')
    route.query = { key: 'key-b' }
    await w.vm.$nextTick()
    await flushPromises()
    const inputs = w.findAll('input').map((i) => (i.element as HTMLInputElement).value)
    expect(inputs).toContain('key-b')
    expect(inputs).not.toContain('password-for-a')
  })

  it('SecretsSettings defers a requested key while the list loads, without an error', async () => {
    let settle: (v: unknown[]) => void = () => {}
    listSecrets.mockReturnValue(new Promise((res) => { settle = res }))
    route.query = { key: 'key-a' }
    const w = mount(SecretsSettings, { global })
    await flushPromises()
    expect(w.text()).not.toContain('Failed to load secrets')
    settle([])
    await flushPromises()
    expect((w.findAll('input').map((i) => (i.element as HTMLInputElement).value))).toContain('key-a')
  })

  it('SecretsSettings reopens a key when ?key=A returns after the link was cleared', async () => {
    listSecrets.mockResolvedValue([{ key: 'key-a', category: 'sso', description: '' }])
    route.query = { key: 'key-a' }
    const w = mount(SecretsSettings, { global })
    await flushPromises()
    const cancelled = () => w.findAll('button').find((b) => b.text().includes('Cancel'))
    expect(cancelled()).toBeDefined()
    await cancelled()!.trigger('click')
    expect(cancelled()).toBeUndefined()
    route.query = {}
    await w.vm.$nextTick()
    route.query = { key: 'key-a' }
    await w.vm.$nextTick()
    await flushPromises()
    expect(cancelled()).toBeDefined()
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

  it('badge classes: api_token illus-2, service illus-3, sso illus-2, llm illus-3 (#22661)', async () => {
    route.query = {}
    listSecrets.mockResolvedValue([
      { id: '1', key: 'plain:a', category: 'api_token' },
      { id: '2', key: 'plain:b', category: 'service' },
      { id: '3', key: 'sso:provider:p1:client_secret', category: 'system' },  // pragma: allowlist secret
      { id: '4', key: 'llm:provider:openai:api_key', category: 'system' },  // pragma: allowlist secret
    ])
    const w = mount(SecretsSettings, { global })
    await flushPromises()
    const badges = w.findAll('span.rounded-full')
    expect(badges[0].classes()).toContain('bg-autobot-illus-2-tint')
    expect(badges[1].classes()).toContain('bg-autobot-illus-3-tint')
    expect(badges[2].classes()).toContain('bg-autobot-illus-2-tint')
    expect(badges[3].classes()).toContain('bg-autobot-illus-3-tint')
  })

  it('?key=sso:... prefills category sso in the add form (#22661)', async () => {
    listSecrets.mockResolvedValue([])
    route.query = { key: 'sso:provider:x:client_secret' }  // pragma: allowlist secret
    const w = mount(SecretsSettings, { global })
    await flushPromises()
    const selects = w.findAll('select').map((s) => (s.element as HTMLSelectElement).value)
    expect(selects).toContain('sso')
  })
})
