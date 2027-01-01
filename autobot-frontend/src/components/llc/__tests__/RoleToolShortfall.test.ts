// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #14844: "missing", "not measured" and nothing are three answers, and a failed read is none of them.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

import RoleToolShortfall from '../RoleToolShortfall.vue'

const row = (workflow_id: string, state: string, missing: string[] = [], role_id = 'r1') => ({
  role_id, role_name: 'Sales', workflow_id, state, missing, measured: true,
})

async function mountShortfall() {
  const wrapper = mount(RoleToolShortfall, { props: { companyId: 'c1', roleId: 'r1' }, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('RoleToolShortfall', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('says missing and not measured, and nothing for an equipped or another role', async () => {
    get.mockResolvedValue({
      rows: [row('a', 'missing', ['crm']), row('b', 'not_measured'), row('c', 'ok'), row('d', 'missing', ['x'], 'r2')],
    })
    const w = await mountShortfall()

    expect(w.get('[data-testid="tool-gap-a"]').text()).toBe('a: missing: crm')
    expect(w.get('[data-testid="tool-gap-b"]').text()).toBe('b: not measured')
    expect(w.find('[data-testid="tool-gap-c"]').exists()).toBe(false)
    expect(w.find('[data-testid="tool-gap-d"]').exists()).toBe(false)
  })

  it('shows a failed read with a Retry instead of silence', async () => {
    get.mockRejectedValueOnce(new Error('HTTP 503')).mockResolvedValueOnce({ rows: [row('a', 'not_measured')] })
    const w = await mountShortfall()
    expect(w.find('[data-testid="role-tool-shortfall-failed"]').exists()).toBe(true)

    await w.get('[data-testid="role-tool-shortfall-retry"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="tool-gap-a"]').exists()).toBe(true)
  })
})
