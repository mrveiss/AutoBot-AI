// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import DisposalPolicySettings from './DisposalPolicySettings.vue'
import en from '@/locales/en.json'

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    getAuthHeaders: () => ({}),
  }),
}))

// vue-i18n 11 requires app.use(); install a real i18n plugin since the
// template uses the global $t (#11359).
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

describe('DisposalPolicySettings', () => {
  beforeEach(() => {
    global.fetch = vi.fn(async () => ({
      ok: true,
      status: 200,
      headers: new Headers(),
      json: async () => ({ value: JSON.stringify({ retention_days: 14, require_approval: true }) }),
    })) as unknown as typeof fetch
  })

  it('loads the current policy on mount', async () => {
    const wrapper = mount(DisposalPolicySettings, { global: { plugins: [i18n] } })
    await flushPromises()
    const number = wrapper.find('input[type="number"]').element as HTMLInputElement
    expect(number.value).toBe('14')
  })

  it('PUTs the policy as JSON on save', async () => {
    const wrapper = mount(DisposalPolicySettings, { global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.find('button[data-test="save-policy"]').trigger('click')
    await flushPromises()
    const putCall = (global.fetch as ReturnType<typeof vi.fn>).mock.calls.find((c) => c[1]?.method === 'PUT')
    expect(putCall).toBeTruthy()
    expect(putCall![0]).toContain('/api/settings/llc.project_disposal_policy')
  })
  it('a save refused as stale shows the reload prompt, and reloading reads the policy again (#18493)', async () => {
    const get = {
      ok: true,
      status: 200,
      headers: new Headers({ ETag: '"v1"' }),
      json: async () => ({ value: JSON.stringify({ retention_days: 14, require_approval: true }) }),
    }
    global.fetch = vi.fn(async (_url, opts) =>
      opts?.method === 'PUT' ? { ok: false, status: 409, headers: new Headers() } : get
    ) as unknown as typeof fetch
    const wrapper = mount(DisposalPolicySettings, { global: { plugins: [i18n] } })
    await flushPromises()

    await wrapper.find('button[data-test="save-policy"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(en.settings.settingConflict.message)
    await wrapper.find('button[data-test="reload-policy"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.settings.settingConflict.message)
  })
})
